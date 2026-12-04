//go:build windows

package main

import (
	"errors"
	"fmt"
	"os"
	"syscall"
	"testing"
	"time"
)

// Control completion independently of the service clock, without touching
// the host firewall, registry, services, or browser processes.
type gateTest struct {
	t      *testing.T
	gate   recoveryGate
	now    time.Time
	writes []string
	done   chan error
}

func newGateTest(t *testing.T) *gateTest {
	h := &gateTest{t: t, now: time.Unix(100, 0)}
	h.gate.start = func(enable, maintenance bool) <-chan error {
		action := "release"
		if enable {
			action = "block"
		} else if maintenance {
			action = "maintenance"
		}
		h.writes = append(h.writes, action)
		h.done = make(chan error, 1)
		return h.done
	}
	return h
}

func (h *gateTest) tick(after time.Duration, maintenance, healthy, recovered bool, writes string) {
	h.t.Helper()
	h.now = h.now.Add(after)
	if got := h.gate.reconcile(h.now, maintenance, healthy); got != recovered {
		h.t.Fatalf("recovered = %v, want %v (writes %v)", got, recovered, h.writes)
	}
	if got := fmt.Sprint(h.writes); got != writes {
		h.t.Fatalf("writes = %s, want %s", got, writes)
	}
}

func TestGateWaitsForSlowActivationAndRetriesRelease(t *testing.T) {
	h := newGateTest(t)
	h.tick(0, false, false, false, "[block]")
	h.tick(pollInterval, false, true, false, "[block]")
	h.tick(2500*time.Millisecond, false, true, false, "[block]")
	h.done <- nil
	h.tick(0, false, true, false, "[block release]")
	h.done <- errors.New("firewall unavailable")
	h.tick(0, false, true, false, "[block release]")
	h.tick(gateRetry-pollInterval, false, true, false, "[block release]")
	h.tick(pollInterval, false, true, false, "[block release release]")
	h.done <- nil
	h.tick(0, false, true, true, "[block release release]")
	h.tick(time.Minute, false, true, false, "[block release release]")
}

func TestGateHealthyStartupReconcilesOnceAndRetriesFailure(t *testing.T) {
	h := newGateTest(t)
	h.tick(0, false, true, false, "[]")
	h.tick(stableWindow-pollInterval, false, true, false, "[]")
	h.tick(pollInterval, false, true, false, "[release]")
	h.done <- errors.New("timeout")
	h.tick(0, false, true, false, "[release]")
	h.tick(gateRetry, false, true, false, "[release release]")
	h.done <- nil
	h.tick(0, false, true, false, "[release release]")
	h.tick(time.Minute, false, true, false, "[release release]")
}

func TestGateRechecksHealthAfterDelayedWrites(t *testing.T) {
	h := newGateTest(t)
	h.tick(0, false, false, false, "[block]")
	h.tick(0, false, true, false, "[block]")
	h.tick(stableWindow, false, true, false, "[block]")
	h.done <- nil
	h.tick(0, false, false, false, "[block]")
	h.tick(0, false, true, false, "[block]")
	h.tick(stableWindow, false, true, false, "[block release]")
	h.tick(0, false, false, false, "[block release]")
	h.done <- nil
	h.tick(0, false, false, false, "[block release block]")
	h.done <- errors.New("failed activation")
	h.tick(0, false, false, false, "[block release block]")
	h.tick(gateRetry, false, false, false, "[block release block block]")
}

func TestGateMaintenanceWaitsRetriesAndReblocksOnExpiry(t *testing.T) {
	h := newGateTest(t)
	h.tick(0, false, false, false, "[block]")
	h.tick(time.Second, true, false, false, "[block]")
	h.done <- nil
	h.tick(0, true, false, false, "[block maintenance]")
	h.done <- errors.New("timeout")
	h.tick(0, true, false, false, "[block maintenance]")
	h.tick(gateRetry, true, false, false, "[block maintenance maintenance]")
	h.tick(0, false, false, false, "[block maintenance maintenance]")
	h.done <- nil
	h.tick(0, false, false, false, "[block maintenance maintenance block]")
}

func TestGateRequestWaitsForFreshSuccessfulRelease(t *testing.T) {
	t.Setenv("ProgramData", t.TempDir())
	if err := os.MkdirAll(programDataDir(), 0700); err != nil {
		t.Fatal(err)
	}
	h := newGateTest(t)
	h.tick(0, false, true, false, "[]")
	h.tick(stableWindow, false, true, false, "[release]")
	if err := os.WriteFile(gateRequestPath(), nil, 0600); err != nil {
		t.Fatal(err)
	}
	h.gate.checkRequest()
	h.done <- nil
	h.tick(0, false, true, false, "[release]")
	h.gate.confirmRequest(h.now, false)
	if _, err := os.Stat(gateRequestPath()); err != nil {
		t.Fatal("write predating request acknowledged")
	}
	h.gate.checkRequest()
	h.tick(0, false, true, false, "[release release]")
	h.done <- errors.New("release failed")
	h.tick(0, false, true, false, "[release release]")
	h.gate.confirmRequest(h.now, false)
	if _, err := os.Stat(gateRequestPath()); err != nil {
		t.Fatal("failed release acknowledged")
	}
	// A pending administrative request cannot override a new absence.
	h.tick(0, false, false, false, "[release release block]")
	h.done <- nil
	h.tick(0, false, false, false, "[release release block]")
	h.gate.confirmRequest(h.now, false)
	if _, err := os.Stat(gateRequestPath()); err != nil {
		t.Fatal("request acknowledged while blocked")
	}
	h.tick(0, false, true, false, "[release release block]")
	h.tick(stableWindow, false, true, false, "[release release block release]")
	h.gate.confirmRequest(h.now, false)
	if _, err := os.Stat(gateRequestPath()); err != nil {
		t.Fatal("in-flight release acknowledged")
	}
	h.done <- nil
	h.tick(0, false, true, true, "[release release block release]")
	h.gate.confirmRequest(h.now, false)
	if _, err := os.Stat(gateRequestPath()); !os.IsNotExist(err) {
		t.Fatalf("confirmed release not acknowledged: %v", err)
	}
}

func TestServiceStopRequiresPositiveConfirmation(t *testing.T) {
	for _, state := range []uint32{0, serviceRunning, serviceStartPending, serviceStopPending, 7} {
		if err := waitForServiceStop(0, func() (uint32, error) { return state, nil }); err == nil {
			t.Fatalf("non-stopped service accepted: %d", state)
		}
	}
	if err := waitForServiceStop(0, func() (uint32, error) {
		return serviceStopped, errors.New("access denied")
	}); err == nil {
		t.Fatal("unreadable service state accepted")
	}
	calls := 0
	if err := waitForServiceStop(time.Second, func() (uint32, error) {
		calls++
		if calls == 1 {
			return serviceStopPending, nil
		}
		return serviceStopped, nil
	}); err != nil || calls != 2 {
		t.Fatalf("delayed stop was not awaited: calls=%d err=%v", calls, err)
	}
}

func TestGateWriterOwnershipIsExclusiveAndReusable(t *testing.T) {
	t.Setenv("ProgramData", t.TempDir())
	if err := os.MkdirAll(programDataDir(), 0700); err != nil {
		t.Fatal(err)
	}
	first, err := acquireGateOwner()
	if err != nil {
		t.Fatal(err)
	}
	second, conflict := acquireGateOwner()
	if err := syscall.CloseHandle(first); err != nil {
		t.Fatal(err)
	}
	if conflict == nil {
		syscall.CloseHandle(second)
		t.Fatal("two writers acquired the gate simultaneously")
	}
	next, err := acquireGateOwner()
	if err != nil {
		t.Fatalf("writer ownership did not transfer: %v", err)
	}
	syscall.CloseHandle(next)
}

func interactiveTaskXML(command, args, enabled, logonType string) string {
	return fmt.Sprintf(`<Task><Principals><Principal><UserId>S-1-5-21-123</UserId>`+
		`<LogonType>%s</LogonType></Principal></Principals><Settings><Enabled>%s</Enabled></Settings>`+
		`<Actions><Exec><Command>%s</Command><Arguments>%s</Arguments></Exec></Actions></Task>`,
		logonType, enabled, command, args)
}

func TestInteractiveTaskRequiresRegisteredExecutable(t *testing.T) {
	expected := `C:\Program Files\NovaBlock\NovaBlock.exe`
	valid := interactiveTaskXML(expected, "", "true", "InteractiveToken")
	if err := validateInteractiveTaskXML(valid, expected); err != nil {
		t.Fatalf("valid task rejected: %v", err)
	}
	for _, value := range []string{
		interactiveTaskXML(`C:\Temp\NovaBlock.exe`, "", "true", "InteractiveToken"),
		interactiveTaskXML(expected, "--service-run", "true", "InteractiveToken"),
		interactiveTaskXML(expected, "", "false", "InteractiveToken"),
		interactiveTaskXML(expected, "", "true", "Password"),
	} {
		if err := validateInteractiveTaskXML(value, expected); err == nil {
			t.Fatalf("unsafe task accepted: %s", value)
		}
	}
}

func TestTaskValueDecodesXmlPath(t *testing.T) {
	path := `C:\A & B\NovaBlock.exe`
	xml := interactiveTaskXML(`C:\A &amp; B\NovaBlock.exe`, "", "true", "InteractiveToken")
	if err := validateInteractiveTaskXML(xml, path); err != nil {
		t.Fatalf("escaped registered path rejected: %v", err)
	}
}

func TestRegisteredAppPathParsing(t *testing.T) {
	output := "HKEY_LOCAL_MACHINE\\Software\\Microsoft\\Windows\\CurrentVersion\\Run\n" +
		"    NovaBlock    REG_SZ    \"C:\\Program Files\\NovaBlock\\NovaBlock.exe\"\n"
	path, err := parseRegisteredAppPath(output)
	if err != nil || path != `C:\Program Files\NovaBlock\NovaBlock.exe` {
		t.Fatalf("registered path parse failed: %q %v", path, err)
	}
	if _, err := parseRegisteredAppPath("no value"); err == nil {
		t.Fatal("missing registered path accepted")
	}
}

func TestProcessIdentityRequiresSameRegisteredExecutable(t *testing.T) {
	if !sameExecutablePath(`\\?\C:\Apps\NovaBlock.exe`, `c:\apps\novablock.exe`) {
		t.Fatal("same installed executable not recognized")
	}
	if sameExecutablePath(`C:\Temp\NovaBlock.exe`, `C:\Apps\NovaBlock.exe`) {
		t.Fatal("renamed executable in another directory accepted")
	}
	if sameExecutablePath("", `C:\Apps\NovaBlock.exe`) {
		t.Fatal("missing executable path accepted")
	}
}
