//go:build windows

package main

import (
	"bytes"
	"context"
	"crypto/sha256"
	"errors"
	"fmt"
	"html"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"time"
	"unsafe"
)

const (
	releaseVersion = "v1.0.37"

	// Internal identifiers are intentionally kept out of user-facing docs.
	serviceName   = "AegisRecovery_7C31"
	displayName   = "Aegis Recovery Runtime"
	installedFile = "runtime_7c31.exe"
	gateRuleName  = "AegisRecoveryGate_7C31"
	aclRepairTask = "AegisRecoveryRepair_7C31"

	appTaskName   = "NovaBlockApp"
	mainMutexName = `Global\NovaBlock_SingleInstance_Mutex`

	pollInterval         = 5 * time.Millisecond
	browserSweepInterval = 12 * time.Millisecond
	stableWindow         = 120 * time.Millisecond
	restartRetry         = 350 * time.Millisecond
	gateRetry            = time.Second
	gateTimeout          = 3 * time.Second
	serviceStopTimeout   = 10 * time.Second
	heartbeatInterval    = 250 * time.Millisecond
	maintenanceMaxAge    = 30 * time.Minute
)

var defaultAction = "install"

var (
	kernel32 = syscall.NewLazyDLL("kernel32.dll")
	advapi32 = syscall.NewLazyDLL("advapi32.dll")
	shell32  = syscall.NewLazyDLL("shell32.dll")
	user32   = syscall.NewLazyDLL("user32.dll")

	procOpenMutexW               = kernel32.NewProc("OpenMutexW")
	procCloseHandle              = kernel32.NewProc("CloseHandle")
	procCreateToolhelp32Snapshot = kernel32.NewProc("CreateToolhelp32Snapshot")
	procProcess32FirstW          = kernel32.NewProc("Process32FirstW")
	procProcess32NextW           = kernel32.NewProc("Process32NextW")
	procOpenProcess              = kernel32.NewProc("OpenProcess")
	procTerminateProcess         = kernel32.NewProc("TerminateProcess")
	procWaitForSingleObject      = kernel32.NewProc("WaitForSingleObject")
	procQueryFullProcessImageW   = kernel32.NewProc("QueryFullProcessImageNameW")

	procStartServiceCtrlDispatcherW   = advapi32.NewProc("StartServiceCtrlDispatcherW")
	procRegisterServiceCtrlHandlerExW = advapi32.NewProc("RegisterServiceCtrlHandlerExW")
	procSetServiceStatus              = advapi32.NewProc("SetServiceStatus")
	procOpenSCManagerW                = advapi32.NewProc("OpenSCManagerW")
	procOpenServiceW                  = advapi32.NewProc("OpenServiceW")
	procQueryServiceStatus            = advapi32.NewProc("QueryServiceStatus")
	procCloseServiceHandle            = advapi32.NewProc("CloseServiceHandle")

	procIsUserAnAdmin = shell32.NewProc("IsUserAnAdmin")
	procMessageBoxW   = user32.NewProc("MessageBoxW")
)

const (
	synchronize       = 0x00100000
	errorAccessDenied = 5
	errorFileNotFound = 2

	th32csSnapProcess       = 0x00000002
	processTerminate        = 0x0001
	processQueryLimitedInfo = 0x1000
	waitTimeout             = 0x00000102

	serviceWin32OwnProcess = 0x00000010
	serviceStop            = 0x00000001
	serviceShutdown        = 0x00000005
	serviceControlStop     = 0x00000001
	serviceControlShutdown = 0x00000005
	serviceStartPending    = 0x00000002
	serviceStopPending     = 0x00000003
	serviceRunning         = 0x00000004
	serviceStopped         = 0x00000001
	serviceAcceptStop      = 0x00000001
	serviceAcceptShutdown  = 0x00000004
)

type serviceTableEntry struct {
	name *uint16
	proc uintptr
}

type serviceStatus struct {
	serviceType             uint32
	currentState            uint32
	controlsAccepted        uint32
	win32ExitCode           uint32
	serviceSpecificExitCode uint32
	checkPoint              uint32
	waitHint                uint32
}

type processEntry32 struct {
	size            uint32
	cntUsage        uint32
	processID       uint32
	defaultHeapID   uintptr
	moduleID        uint32
	cntThreads      uint32
	parentProcessID uint32
	priClassBase    int32
	flags           uint32
	exeFile         [260]uint16
}

var (
	stopOnce            sync.Once
	stopCh              = make(chan struct{})
	serviceStatusHandle uintptr
	mainIdentityMu      sync.Mutex
	mainIdentityChecked time.Time
	mainIdentityValid   bool
	appPathMu           sync.Mutex
	appPathChecked      time.Time
	appPathCached       string
)

var browserNames = map[string]struct{}{
	"chrome.exe":            {},
	"msedge.exe":            {},
	"brave.exe":             {},
	"firefox.exe":           {},
	"opera.exe":             {},
	"vivaldi.exe":           {},
	"ucbrowser.exe":         {},
	"ucbrowserlauncher.exe": {},
	"iexplore.exe":          {},
	"tor.exe":               {},
}

var predecessorServices = []string{
	"NovaBlockService",
	"NovaBlockGuardian",
	"NovaBlockRecoveryGuard",
	"SessionContinuitySvc",
}

var predecessorTasks = []string{
	"NovaBlockRecoveryGuard",
	"NovaBlockRecoveryGuardStartup",
	"NovaBlockRecoveryGuardLogon",
}

var predecessorRules = []string{
	"NovaBlock Recovery Guard",
	"Session Continuity Network Gate",
}

var predecessorFiles = []string{
	"NovaBlockRecoveryGuard.exe",
	"recovery_guard.heartbeat",
	"recovery_guard.active",
	"SessionContinuity.exe",
	"session_continuity.heartbeat",
	"session_continuity.probe",
	"RECOVERY_LAYER_VERSION.txt",
}

var predecessorProcessNames = map[string]struct{}{
	"novablockrecoveryguard.exe": {},
	"sessioncontinuity.exe":      {},
}

func main() {
	action := defaultAction
	interactiveLaunch := len(os.Args) == 1
	if len(os.Args) > 1 {
		action = strings.ToLower(strings.TrimSpace(os.Args[1]))
	}

	var err error
	switch action {
	case "--service", "service":
		err = runAsService()
	case "--probe", "probe":
		err = probe()
	case "--status", "status":
		err = statusCheck()
	case "--repair", "--reactivate", "repair", "reactivate", "install":
		err = installOrRepair()
	case "--repair-network", "repair-network":
		err = repairNetworkState()
	case "--maintenance-pause", "maintenance-pause":
		err = maintenancePause()
	case "--service-acl-repair":
		err = repairServiceACLAsSystem()
	case "--version", "version":
		fmt.Println(releaseVersion)
		return
	default:
		err = fmt.Errorf("unknown action: %s", action)
	}
	if err != nil {
		logLine("ERROR: %v", err)
		fmt.Fprintln(os.Stderr, err)
		if interactiveLaunch {
			showMessage("NovaBlock v1.0.37 - echec", "La reparation a echoue :\n\n"+err.Error(), true)
		}
		os.Exit(1)
	}
	if interactiveLaunch {
		showMessage("NovaBlock v1.0.37", "Installation et controle de sante termines avec succes.", false)
	}
}

func showMessage(title string, message string, isError bool) {
	titlePtr, titleErr := syscall.UTF16PtrFromString(title)
	messagePtr, messageErr := syscall.UTF16PtrFromString(message)
	if titleErr != nil || messageErr != nil {
		return
	}
	flags := uintptr(0x40) // MB_ICONINFORMATION
	if isError {
		flags = 0x10 // MB_ICONERROR
	}
	procMessageBoxW.Call(0, uintptr(unsafe.Pointer(messagePtr)), uintptr(unsafe.Pointer(titlePtr)), flags)
}

func programDataDir() string {
	base := os.Getenv("ProgramData")
	if base == "" {
		base = `C:\ProgramData`
	}
	return filepath.Join(base, "NovaBlock")
}

func installedPath() string   { return filepath.Join(programDataDir(), installedFile) }
func heartbeatPath() string   { return filepath.Join(programDataDir(), "recovery_v134.heartbeat") }
func gateRequestPath() string { return filepath.Join(programDataDir(), "recovery_v134.recheck") }
func logPath() string         { return filepath.Join(programDataDir(), "update_v134.log") }
func aclRepairMarkerPath() string {
	return filepath.Join(programDataDir(), "recovery_v134.acl-repair")
}

func logLine(format string, args ...any) {
	_ = os.MkdirAll(programDataDir(), 0o755)
	f, err := os.OpenFile(logPath(), os.O_CREATE|os.O_APPEND|os.O_WRONLY, 0o644)
	if err != nil {
		return
	}
	defer f.Close()
	_, _ = fmt.Fprintf(f, "%s "+format+"\r\n", append([]any{time.Now().Format("2006-01-02 15:04:05.000")}, args...)...)
}

func probe() error {
	if runtimeUnsupported() {
		return errors.New("Windows APIs required by the recovery layer are unavailable")
	}
	_ = os.MkdirAll(programDataDir(), 0o755)
	logLine("probe ok (%s)", releaseVersion)
	return nil
}

func runtimeUnsupported() bool {
	return procOpenMutexW.Find() != nil || procStartServiceCtrlDispatcherW.Find() != nil || procSetServiceStatus.Find() != nil
}

func isAdmin() bool {
	r, _, _ := procIsUserAnAdmin.Call()
	return r != 0
}

func requireAdmin() error {
	if !isAdmin() {
		return errors.New("administrator privileges are required")
	}
	return nil
}

func runCommand(name string, args ...string) (string, error) {
	ctx := context.Background()
	// Gate changes and their registry identity check must finish on service stop.
	if name == "netsh" || name == "netsh.exe" || name == "reg.exe" {
		var cancel context.CancelFunc
		ctx, cancel = context.WithTimeout(ctx, gateTimeout)
		defer cancel()
	}
	cmd := exec.CommandContext(ctx, name, args...)
	cmd.SysProcAttr = &syscall.SysProcAttr{HideWindow: true}
	if ctx.Done() != nil {
		cmd.WaitDelay = 250 * time.Millisecond
	}
	var buf bytes.Buffer
	cmd.Stdout = &buf
	cmd.Stderr = &buf
	err := cmd.Run()
	if err != nil {
		if ctx.Err() != nil {
			err = ctx.Err()
		}
		return buf.String(), fmt.Errorf("%s %s: %w (%s)", name, strings.Join(args, " "), err, strings.TrimSpace(buf.String()))
	}
	return buf.String(), nil
}

func runBestEffort(name string, args ...string) {
	_, _ = runCommand(name, args...)
}

func runLoggedBestEffort(name string, args ...string) {
	out, err := runCommand(name, args...)
	if err != nil {
		logLine("command failed: %s %s: %v output=%s", name, strings.Join(args, " "), err, strings.TrimSpace(out))
	}
}

func installOrRepair() error {
	if err := requireAdmin(); err != nil {
		return err
	}
	if err := probe(); err != nil {
		return err
	}
	logLine("install/repair start")
	if err := os.MkdirAll(programDataDir(), 0o755); err != nil {
		return err
	}
	if err := validateInteractiveTask(); err != nil {
		return err
	}
	if serviceIsRunning() && freshHeartbeat(2*time.Second) &&
		installedBinaryMatchesSelf() && !predecessorServicesPresent() {
		if mainRunning() {
			if err := requestGateCheck(); err != nil {
				return err
			}
		}
		logLine("install/repair already healthy")
		fmt.Println("NovaBlock v1.0.37 recovery layer: OK")
		return nil
	}

	if err := ensureServiceMaintenanceAccess(); err != nil {
		return fmt.Errorf("prepare recovery service maintenance: %w", err)
	}
	runBestEffort("sc.exe", "stop", serviceName)
	if err := withStoppedService(installStoppedRuntime); err != nil {
		return err
	}

	runBestEffort("sc.exe", "start", serviceName)
	if err := waitFreshHeartbeat(8 * time.Second); err != nil {
		return fmt.Errorf("recovery component did not become healthy: %w", err)
	}
	if err := waitForPredecessorRemoval(8 * time.Second); err != nil {
		return err
	}
	tightenServiceACL()

	if mainRunning() {
		if err := requestGateCheck(); err != nil {
			return err
		}
	}
	logLine("install/repair complete")
	fmt.Println("NovaBlock v1.0.37 recovery layer: OK")
	return nil
}

func installStoppedRuntime() error {
	if err := os.Remove(heartbeatPath()); err != nil && !os.IsNotExist(err) {
		return err
	}
	if err := installSelfCopy(); err != nil {
		return fmt.Errorf("install recovery runtime: %w", err)
	}
	if err := ensureService(); err != nil {
		return fmt.Errorf("register recovery service: %w", err)
	}
	if err := ensureGateRule(); err != nil {
		return fmt.Errorf("prepare fail-closed gate: %w", err)
	}
	return nil
}

func installSelfCopy() error {
	self, err := os.Executable()
	if err != nil {
		return err
	}
	self, _ = filepath.Abs(self)
	dst := installedPath()
	dstAbs, _ := filepath.Abs(dst)
	if strings.EqualFold(self, dstAbs) {
		return nil
	}
	in, err := os.Open(self)
	if err != nil {
		return err
	}
	defer in.Close()
	tmp := dst + ".new"
	out, err := os.Create(tmp)
	if err != nil {
		return err
	}
	_, copyErr := io.Copy(out, in)
	closeErr := out.Close()
	if copyErr != nil {
		return copyErr
	}
	if closeErr != nil {
		return closeErr
	}

	deadline := time.Now().Add(5 * time.Second)
	for {
		// Go's Windows rename uses MOVEFILE_REPLACE_EXISTING. Keep the previous
		// executable intact if Defender or a still-running process rejects this
		// replacement; removing it first creates an avoidable recovery gap.
		if err := os.Rename(tmp, dst); err == nil {
			return nil
		}
		if time.Now().After(deadline) {
			return fmt.Errorf("could not replace %s", dst)
		}
		time.Sleep(50 * time.Millisecond)
	}
}

func fileSHA256(path string) ([sha256.Size]byte, error) {
	var empty [sha256.Size]byte
	f, err := os.Open(path)
	if err != nil {
		return empty, err
	}
	defer f.Close()
	h := sha256.New()
	if _, err = io.Copy(h, f); err != nil {
		return empty, err
	}
	var sum [sha256.Size]byte
	copy(sum[:], h.Sum(nil))
	return sum, nil
}

func installedBinaryMatchesSelf() bool {
	self, err := os.Executable()
	if err != nil {
		return false
	}
	selfHash, err := fileSHA256(self)
	if err != nil {
		return false
	}
	installedHash, err := fileSHA256(installedPath())
	return err == nil && selfHash == installedHash
}

func ensureGateRule() error {
	// Preserve an existing gate's enabled state through replacement. Only the
	// running service may release it after verifying stability or maintenance.
	if _, err := runCommand("netsh", "advfirewall", "firewall", "show", "rule", "name="+gateRuleName); err == nil {
		_, err = runCommand("netsh", "advfirewall", "firewall", "set", "rule", "name="+gateRuleName,
			"new", "dir=out", "action=block", "profile=any")
		return err
	}
	state := "yes"
	if maintenanceActive() || verifiedMainNow() {
		state = "no"
	}
	_, err := runCommand("netsh", "advfirewall", "firewall", "add", "rule",
		"name="+gateRuleName, "dir=out", "action=block", "enable="+state, "profile=any")
	return err
}

func setGate(enable bool) error {
	state := "no"
	if enable {
		state = "yes"
	}
	_, err := runCommand("netsh", "advfirewall", "firewall", "set", "rule", "name="+gateRuleName, "new", "enable="+state)
	if err != nil {
		logLine("gate enable=%s failed: %v", state, err)
	}
	return err
}

func ensureService() error {
	bin := fmt.Sprintf(`"%s" --service`, installedPath())
	if _, err := runCommand("sc.exe", "query", serviceName); err == nil {
		if _, err = runCommand("sc.exe", "config", serviceName, "binPath=", bin, "start=", "auto"); err != nil {
			return err
		}
	} else {
		if _, err = runCommand("sc.exe", "create", serviceName,
			"binPath=", bin, "start=", "auto", "type=", "own", "error=", "normal", "DisplayName=", displayName); err != nil {
			return err
		}
	}
	runBestEffort("sc.exe", "description", serviceName, "Application recovery runtime")
	runBestEffort("sc.exe", "failure", serviceName, "reset=", "86400", "actions=", "restart/1000/restart/1000/restart/5000")
	runBestEffort("sc.exe", "failureflag", serviceName, "1")
	return nil
}

func validateInteractiveTask() error {
	out, err := runCommand("schtasks.exe", "/Query", "/TN", appTaskName, "/XML")
	if err != nil {
		return fmt.Errorf("required interactive app task is unavailable: %w", err)
	}
	expected, err := registeredAppPath()
	if err != nil {
		return fmt.Errorf("registered app unavailable: %w", err)
	}
	return validateInteractiveTaskXML(out, expected)
}

func validateInteractiveTaskXML(out string, expected string) error {
	compact := strings.ToLower(strings.Join(strings.Fields(out), ""))
	if !strings.Contains(compact, "<logontype>interactivetoken</logontype>") {
		return errors.New("app task must use an interactive user token")
	}
	if strings.Contains(compact, "<userid>s-1-5-18</userid>") ||
		strings.Contains(compact, "<userid>system</userid>") {
		return errors.New("app task must not run as LocalSystem")
	}
	if strings.Contains(compact, "<enabled>false</enabled>") ||
		strings.TrimSpace(taskXMLValue(out, "Arguments")) != "" {
		return errors.New("app task action is not a supported interactive NovaBlock launch")
	}
	command := strings.Trim(taskXMLValue(out, "Command"), `"`)
	if command == "" ||
		!strings.EqualFold(filepath.Clean(command), filepath.Clean(expected)) {
		return errors.New("app task command differs from the registered NovaBlock executable")
	}
	return nil
}

func taskXMLValue(source string, tag string) string {
	lower := strings.ToLower(source)
	open := "<" + strings.ToLower(tag) + ">"
	closeTag := "</" + strings.ToLower(tag) + ">"
	start := strings.Index(lower, open)
	if start < 0 {
		return ""
	}
	start += len(open)
	end := strings.Index(lower[start:], closeTag)
	if end < 0 {
		return ""
	}
	return html.UnescapeString(strings.TrimSpace(source[start : start+end]))
}

func registeredAppPath() (string, error) {
	out, err := runCommand("reg.exe", "query",
		`HKLM\Software\Microsoft\Windows\CurrentVersion\Run`, "/v", "NovaBlock")
	if err != nil {
		return "", err
	}
	return parseRegisteredAppPath(out)
}

func parseRegisteredAppPath(out string) (string, error) {
	for _, line := range strings.Split(out, "\n") {
		upper := strings.ToUpper(line)
		marker := strings.Index(upper, "REG_SZ")
		if marker >= 0 && strings.Contains(upper[:marker], "NOVABLOCK") {
			value := strings.TrimSpace(line[marker+len("REG_SZ"):])
			if value != "" {
				return strings.Trim(value, `"`), nil
			}
		}
	}
	return "", errors.New("registered NovaBlock executable path is missing")
}

func loosenServiceACL() error {
	const maintenanceACL = "D:(A;;CCDCLCSWRPWPDTLOCRSDRCWDWO;;;SY)(A;;CCDCLCSWRPWPDTLOCRSDRCWDWO;;;BA)"
	_, err := runCommand("sc.exe", "sdset", serviceName, maintenanceACL)
	return err
}

func tightenServiceACL() {
	runBestEffort("sc.exe", "sdset", serviceName,
		"D:(A;;CCLCSWRPWPDTLOCRRC;;;SY)(A;;CCLCSWLORC;;;BA)(A;;CCLCSWLORC;;;IU)(A;;CCLCSWLORC;;;SU)")
}

func serviceExists() bool {
	return namedServiceExists(serviceName)
}

func namedServiceExists(name string) bool {
	_, err := runCommand("sc.exe", "query", name)
	return err == nil
}

func isLocalSystem() bool {
	out, err := runCommand("whoami.exe", "/user", "/fo", "csv", "/nh")
	return err == nil && strings.Contains(strings.ToUpper(out), "S-1-5-18")
}

func repairServiceACLAsSystem() error {
	if !isLocalSystem() {
		return errors.New("service ACL repair is restricted to LocalSystem")
	}
	if !serviceExists() {
		return errors.New("recovery service does not exist")
	}
	if err := loosenServiceACL(); err != nil {
		return err
	}
	return os.WriteFile(aclRepairMarkerPath(), []byte("ok\r\n"), 0o644)
}

func ensureServiceMaintenanceAccess() error {
	if !serviceExists() {
		return nil
	}
	if err := loosenServiceACL(); err == nil {
		return nil
	}

	self, err := os.Executable()
	if err != nil {
		return err
	}
	marker := aclRepairMarkerPath()
	_ = os.Remove(marker)
	defer os.Remove(marker)
	runBestEffort("schtasks.exe", "/Delete", "/TN", aclRepairTask, "/F")
	defer runBestEffort("schtasks.exe", "/Delete", "/TN", aclRepairTask, "/F")
	action := fmt.Sprintf(`"%s" --service-acl-repair`, self)
	if _, err = runCommand(
		"schtasks.exe", "/Create", "/TN", aclRepairTask, "/TR", action,
		"/SC", "ONCE", "/ST", "00:00", "/RU", "SYSTEM", "/RL", "HIGHEST", "/F",
	); err != nil {
		return fmt.Errorf("create one-time system repair: %w", err)
	}
	if _, err = runCommand("schtasks.exe", "/Run", "/TN", aclRepairTask); err != nil {
		return fmt.Errorf("start one-time system repair: %w", err)
	}

	deadline := time.Now().Add(8 * time.Second)
	for time.Now().Before(deadline) {
		if _, statErr := os.Stat(marker); statErr == nil {
			if err = loosenServiceACL(); err == nil {
				return nil
			}
		}
		time.Sleep(100 * time.Millisecond)
	}
	return errors.New("one-time system ACL repair did not complete")
}

func waitForServiceStop(max time.Duration, query func() (uint32, error)) error {
	deadline := time.Now().Add(max)
	for {
		state, err := query()
		if err != nil {
			return fmt.Errorf("cannot confirm recovery service stop: %w", err)
		}
		if state == serviceStopped {
			return nil
		}
		if !time.Now().Before(deadline) {
			return fmt.Errorf("recovery service did not stop (state %d)", state)
		}
		time.Sleep(100 * time.Millisecond)
	}
}

// Query the numeric SCM state. A missing service permits first installation.
// Access errors, transitional states and localized sc.exe text cannot prove a stop.
func recoveryServiceState() (uint32, error) {
	const (
		scManagerConnect    = 1
		serviceQueryStatus  = 4
		serviceDoesNotExist = syscall.Errno(1060)
	)
	manager, _, err := procOpenSCManagerW.Call(0, 0, scManagerConnect)
	if manager == 0 {
		return 0, err
	}
	defer procCloseServiceHandle.Call(manager)
	name, _ := syscall.UTF16PtrFromString(serviceName)
	service, _, err := procOpenServiceW.Call(manager, uintptr(unsafe.Pointer(name)), serviceQueryStatus)
	if service == 0 {
		if err == serviceDoesNotExist {
			return serviceStopped, nil
		}
		return 0, err
	}
	defer procCloseServiceHandle.Call(service)
	var status serviceStatus
	ok, _, err := procQueryServiceStatus.Call(service, uintptr(unsafe.Pointer(&status)))
	if ok == 0 {
		return 0, err
	}
	return status.currentState, nil
}

// Held by the service through its last pending gate write, or by an installer
// during stopped-only work. Windows releases the exclusive handle on exit.
func acquireGateOwner() (syscall.Handle, error) {
	path, err := syscall.UTF16PtrFromString(filepath.Join(programDataDir(), "recovery_v134.writer"))
	if err != nil {
		return 0, err
	}
	handle, err := syscall.CreateFile(path, syscall.GENERIC_READ, 0, nil, syscall.OPEN_ALWAYS, syscall.FILE_ATTRIBUTE_NORMAL, 0)
	if err != nil {
		return 0, fmt.Errorf("cannot acquire exclusive recovery gate ownership: %w", err)
	}
	return handle, nil
}

func withStoppedService(action func() error) error {
	if err := waitForServiceStop(serviceStopTimeout, recoveryServiceState); err != nil {
		return err
	}
	owner, err := acquireGateOwner()
	if err != nil {
		return err
	}
	defer syscall.CloseHandle(owner)
	if err := waitForServiceStop(0, recoveryServiceState); err != nil {
		return err
	}
	return action()
}

func waitForNamedServiceStop(name string, max time.Duration) {
	deadline := time.Now().Add(max)
	for time.Now().Before(deadline) {
		out, _ := runCommand("sc.exe", "query", name)
		if !strings.Contains(out, ": 4") && !strings.Contains(out, ": 2") && !strings.Contains(out, ": 3") {
			return
		}
		time.Sleep(100 * time.Millisecond)
	}
}

func cleanupPredecessorComponents(forceStuckProcess bool) {
	const maintenanceACL = "D:(A;;CCDCLCSWRPWPDTLOCRSDRCWDWO;;;SY)(A;;CCDCLCSWRPWPDTLOCRSDRCWDWO;;;BA)"
	forceStuckProcess = forceStuckProcess && isLocalSystem()
	for _, name := range predecessorServices {
		runLoggedBestEffort("sc.exe", "sdset", name, maintenanceACL)
		runLoggedBestEffort("sc.exe", "stop", name)
		waitForNamedServiceStop(name, 2*time.Second)
		// Mark deletion before the last-resort process termination so the SCM
		// cannot apply an old automatic-restart policy to the retired runtime.
		runLoggedBestEffort("sc.exe", "delete", name)
		if forceStuckProcess && namedServiceExists(name) {
			terminated := terminateProcessesByName(predecessorProcessNames)
			if terminated > 0 {
				logLine("terminated %d stuck predecessor process(es)", terminated)
				waitForNamedServiceStop(name, time.Second)
			}
			runLoggedBestEffort("sc.exe", "delete", name)
		}
	}
	for _, name := range predecessorTasks {
		runLoggedBestEffort("schtasks.exe", "/Delete", "/TN", name, "/F")
	}
	for _, name := range predecessorRules {
		runLoggedBestEffort("netsh.exe", "advfirewall", "firewall", "delete", "rule", "name="+name)
	}
	for _, name := range predecessorFiles {
		_ = os.Remove(filepath.Join(programDataDir(), name))
	}
}

func predecessorServicesPresent() bool {
	for _, name := range predecessorServices {
		if namedServiceExists(name) {
			return true
		}
	}
	return false
}

func waitForPredecessorRemoval(max time.Duration) error {
	deadline := time.Now().Add(max)
	for time.Now().Before(deadline) {
		if !predecessorServicesPresent() {
			return nil
		}
		time.Sleep(100 * time.Millisecond)
	}
	return errors.New("a predecessor recovery component could not be removed")
}

func maintenancePause() error {
	if err := requireAdmin(); err != nil {
		return err
	}
	// The interactive emergency tool writes this only after its time window
	// and manual challenge have been verified. Ordinary direct calls fail.
	if !markerRecent("shutdown.sentinel") {
		return errors.New("emergency maintenance marker is missing or expired")
	}
	if !serviceExists() {
		return errors.New("recovery service is missing")
	}
	logLine("emergency maintenance pause requested")
	if err := ensureServiceMaintenanceAccess(); err != nil {
		return err
	}
	runBestEffort("sc.exe", "stop", serviceName)
	return withStoppedService(func() error {
		if !markerRecent("shutdown.sentinel") {
			return errors.New("emergency maintenance marker expired")
		}
		if _, err := runCommand("sc.exe", "config", serviceName, "start=", "disabled"); err != nil {
			return fmt.Errorf("disable recovery service for emergency repair: %w", err)
		}
		return setGate(false)
	})
}

func repairNetworkState() error {
	if err := requireAdmin(); err != nil {
		return err
	}
	if !mainRunning() {
		runBestEffort("schtasks", "/Run", "/TN", appTaskName)
		deadline := time.Now().Add(10 * time.Second)
		for time.Now().Before(deadline) && !mainRunning() {
			time.Sleep(50 * time.Millisecond)
		}
	}
	if mainRunning() {
		return requestGateCheck()
	}
	return errors.New("NovaBlock principal absent; le mode fail-closed reste actif")
}

// The request carries no authority or desired state. Only the service chooses
// the action. Concurrent callers can share the same outstanding check.
func requestGateCheck() error {
	if !serviceIsRunning() {
		return errors.New("recovery service is not running")
	}
	path := gateRequestPath()
	file, err := os.OpenFile(path, os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0o600)
	if err == nil {
		if err := file.Close(); err != nil {
			return err
		}
	} else if !os.IsExist(err) {
		return err
	}
	deadline := time.Now().Add(12 * time.Second)
	for time.Now().Before(deadline) {
		if _, err := os.Stat(path); os.IsNotExist(err) {
			if serviceIsRunning() && freshHeartbeat(2*time.Second) && verifiedMainNow() {
				return nil
			}
			return errors.New("recovery service or main identity changed during network repair")
		} else if err != nil {
			return err
		}
		time.Sleep(100 * time.Millisecond)
	}
	return errors.New("recovery service did not confirm gate release")
}

func statusCheck() error {
	if !serviceIsRunning() {
		return errors.New("recovery service is not running")
	}
	if !freshHeartbeat(2 * time.Second) {
		return errors.New("recovery heartbeat is not fresh")
	}
	if !mainRunning() {
		return errors.New("main NovaBlock process identity is not healthy")
	}
	fmt.Println("NovaBlock v1.0.37 recovery layer: healthy")
	return nil
}

func serviceIsRunning() bool {
	state, err := recoveryServiceState()
	return err == nil && state == serviceRunning
}

func waitFreshHeartbeat(max time.Duration) error {
	deadline := time.Now().Add(max)
	for time.Now().Before(deadline) {
		if freshHeartbeat(1500 * time.Millisecond) {
			return nil
		}
		time.Sleep(100 * time.Millisecond)
	}
	return errors.New("heartbeat timeout")
}

func freshHeartbeat(maxAge time.Duration) bool {
	st, err := os.Stat(heartbeatPath())
	if err != nil {
		return false
	}
	age := time.Since(st.ModTime())
	return age >= 0 && age <= maxAge
}

func markerRecent(name string) bool {
	st, err := os.Stat(filepath.Join(programDataDir(), name))
	if err != nil {
		return false
	}
	age := time.Since(st.ModTime())
	return age >= -5*time.Second && age <= maintenanceMaxAge
}

func maintenanceActive() bool {
	return markerRecent("shutdown.sentinel") || markerRecent("update.lock")
}

func mainRunning() bool {
	if !mainMutexPresent() {
		return false
	}
	mainIdentityMu.Lock()
	if time.Since(mainIdentityChecked) < 50*time.Millisecond {
		valid := mainIdentityValid
		mainIdentityMu.Unlock()
		return valid
	}
	mainIdentityMu.Unlock()
	valid := mainProcessMatchesInstallation()
	mainIdentityMu.Lock()
	mainIdentityValid = valid
	mainIdentityChecked = time.Now()
	mainIdentityMu.Unlock()
	return valid
}

func mainMutexPresent() bool {
	name, _ := syscall.UTF16PtrFromString(mainMutexName)
	r, _, e := procOpenMutexW.Call(synchronize, 0, uintptr(unsafe.Pointer(name)))
	if r != 0 {
		procCloseHandle.Call(r)
		return true
	}
	errno, ok := e.(syscall.Errno)
	if ok && uint32(errno) == errorAccessDenied {
		return true
	}
	if ok && uint32(errno) == errorFileNotFound {
		return false
	}
	return false
}

func registeredAppPathCached() string {
	appPathMu.Lock()
	if appPathCached != "" && time.Since(appPathChecked) < time.Second {
		path := appPathCached
		appPathMu.Unlock()
		return path
	}
	appPathMu.Unlock()
	path, err := registeredAppPath()
	if err != nil {
		return ""
	}
	appPathMu.Lock()
	appPathCached = path
	appPathChecked = time.Now()
	appPathMu.Unlock()
	return path
}

func sameExecutablePath(actual string, expected string) bool {
	actual = strings.TrimPrefix(actual, `\\?\`)
	expected = strings.TrimPrefix(expected, `\\?\`)
	return actual != "" && expected != "" &&
		strings.EqualFold(filepath.Clean(actual), filepath.Clean(expected))
}

func mainProcessMatchesInstallation() bool {
	return mainProcessAt(registeredAppPathCached())
}

// Gate release must not rely on either cached identity or a cached registry path.
func verifiedMainNow() bool {
	path, err := registeredAppPath()
	return err == nil && mainMutexPresent() && mainProcessAt(path)
}

func mainProcessAt(expected string) bool {
	data, err := os.ReadFile(filepath.Join(programDataDir(), "main.pid"))
	if err != nil {
		return false
	}
	pid, err := strconv.ParseUint(strings.TrimSpace(string(data)), 10, 32)
	if err != nil || pid == 0 {
		return false
	}
	handle, _, _ := procOpenProcess.Call(processQueryLimitedInfo|synchronize, 0, uintptr(pid))
	if handle == 0 {
		return false
	}
	defer procCloseHandle.Call(handle)
	state, _, _ := procWaitForSingleObject.Call(handle, 0)
	if state != waitTimeout {
		return false
	}
	var image [32768]uint16
	length := uint32(len(image))
	ok, _, _ := procQueryFullProcessImageW.Call(
		handle, 0, uintptr(unsafe.Pointer(&image[0])), uintptr(unsafe.Pointer(&length)))
	if ok == 0 || length == 0 {
		return false
	}
	actual := syscall.UTF16ToString(image[:int(length)])
	return sameExecutablePath(actual, expected)
}

func requestAppRestart() {
	if err := validateInteractiveTask(); err != nil {
		logLine("restart refused because interactive task is invalid: %v", err)
		return
	}
	if out, err := runCommand("schtasks", "/Run", "/TN", appTaskName); err != nil {
		logLine("restart request failed: %v output=%s", err, strings.TrimSpace(out))
	}
}

func terminateProcessesByName(names map[string]struct{}) int {
	snap, _, _ := procCreateToolhelp32Snapshot.Call(th32csSnapProcess, 0)
	invalid := ^uintptr(0)
	if snap == 0 || snap == invalid {
		return 0
	}
	defer procCloseHandle.Call(snap)

	var pe processEntry32
	pe.size = uint32(unsafe.Sizeof(pe))
	ok, _, _ := procProcess32FirstW.Call(snap, uintptr(unsafe.Pointer(&pe)))
	killed := 0
	for ok != 0 {
		exe := strings.ToLower(syscall.UTF16ToString(pe.exeFile[:]))
		if _, match := names[exe]; match {
			h, _, _ := procOpenProcess.Call(processTerminate, 0, uintptr(pe.processID))
			if h != 0 {
				r, _, _ := procTerminateProcess.Call(h, 1)
				procCloseHandle.Call(h)
				if r != 0 {
					killed++
				}
			}
		}
		pe.size = uint32(unsafe.Sizeof(pe))
		ok, _, _ = procProcess32NextW.Call(snap, uintptr(unsafe.Pointer(&pe)))
	}
	return killed
}

func closeBrowsersNative() int {
	return terminateProcessesByName(browserNames)
}

// Only the service loop owns this state. Even across maintenance transitions,
// never start another firewall write until the previous process has exited.
type recoveryGate struct {
	start         func(enable, maintenance bool) <-chan error
	pending       <-chan error
	target, known bool
	retryAt       time.Time
	stableSince   time.Time
	recovering    bool
	requested     bool
}

func (g *recoveryGate) checkRequest() {
	// Never acknowledge a request using a write dispatched before we saw it.
	if g.requested || g.pending != nil {
		return
	}
	if _, err := os.Stat(gateRequestPath()); err == nil {
		g.requested = true
		// Reapply an apparently released rule. An active block remains in
		// force until the normal stability or maintenance checks authorize it.
		if !g.target {
			g.known = false
		}
	}
}

func (g *recoveryGate) confirmRequest(now time.Time, maintenance bool) {
	if !g.requested || g.pending != nil || !g.known || g.target || (!maintenance && !g.stable(now)) {
		return
	}
	if err := os.Remove(gateRequestPath()); err == nil || os.IsNotExist(err) {
		g.requested = false
	}
}

func (g *recoveryGate) stable(now time.Time) bool {
	return !g.stableSince.IsZero() && now.Sub(g.stableSince) >= stableWindow
}

func startGate(enable, maintenance bool) <-chan error {
	done := make(chan error, 1)
	go func() {
		// Recheck at execution time. The previous command may have taken
		// seconds, and a maintenance marker or main identity may have changed.
		if !enable && ((maintenance && !maintenanceActive()) || (!maintenance && !verifiedMainNow())) {
			done <- errors.New("gate release no longer authorized")
			return
		}
		done <- setGate(enable)
	}()
	return done
}

// Return true only when an absence has ended with a confirmed gate release.
func (g *recoveryGate) reconcile(now time.Time, maintenance, healthy bool) bool {
	if maintenance || !healthy {
		g.stableSince = time.Time{}
		g.recovering = !maintenance
	} else if g.stableSince.IsZero() {
		g.stableSince = now
	}

	if g.pending != nil {
		select {
		case err := <-g.pending:
			g.pending = nil
			g.known = err == nil
			if err != nil {
				g.retryAt = now.Add(gateRetry)
			}
		default:
			return false
		}
	}

	stable := g.stable(now)
	if !maintenance && !stable && !g.recovering {
		// Healthy startup: wait for stability before clearing a persisted gate.
		return false
	}
	enable := !maintenance && !stable
	if enable == g.target {
		if g.known {
			if !enable && g.recovering {
				g.recovering = false
				return true
			}
			return false
		}
		if now.Before(g.retryAt) {
			return false
		}
	}
	g.target = enable
	g.known = false
	g.pending = g.start(enable, maintenance)
	return false
}

func writeHeartbeat() {
	_ = os.MkdirAll(programDataDir(), 0o755)
	_ = os.WriteFile(heartbeatPath(), []byte(fmt.Sprintf("%d\r\n", time.Now().UnixMilli())), 0o644)
}

func serviceLoop() {
	logLine("recovery service loop start (%s)", releaseVersion)
	// This process runs as LocalSystem, so it can remove a locked predecessor
	// that an elevated interactive updater could only detect but not replace.
	cleanupPredecessorComponents(true)
	nextHB := time.Time{}
	nextMaintenanceCheck := time.Time{}
	maintenance := false
	gate := recoveryGate{start: startGate}
	var nextSweep, nextRestart time.Time

	for {
		select {
		case <-stopCh:
			if gate.pending != nil {
				<-gate.pending
			}
			logLine("service stop requested")
			return
		default:
		}
		now := time.Now()
		if now.After(nextHB) {
			writeHeartbeat()
			gate.checkRequest()
			nextHB = now.Add(heartbeatInterval)
		}
		if gate.recovering || now.After(nextMaintenanceCheck) {
			maintenance = maintenanceActive()
			nextMaintenanceCheck = now.Add(100 * time.Millisecond)
		}
		healthy := !maintenance && mainRunning()
		// A slow identity lookup at boot does not count toward the stable window.
		now = time.Now()
		// As before, stop sweeping once main is stable, even if a firewall
		// command still needs a retry. Resume immediately on a new absence.
		if !maintenance && (!healthy || (gate.recovering && !gate.stable(now))) {
			// Keep the first sweep synchronous, before either slower command.
			if !gate.recovering || gate.stable(now) {
				logLine("main absence detected")
				nextSweep, nextRestart = now, now
			}
			if !now.Before(nextSweep) {
				killed := closeBrowsersNative()
				if killed > 0 && !gate.recovering {
					logLine("fast browser sweep closed %d process(es)", killed)
				}
				nextSweep = now.Add(browserSweepInterval)
			}
		}
		if gate.reconcile(now, maintenance, healthy) {
			logLine("main recovered and stable after %s", now.Sub(gate.stableSince))
		}
		gate.confirmRequest(now, maintenance)
		if !maintenance && !healthy && !now.Before(nextRestart) {
			go requestAppRestart()
			nextRestart = now.Add(restartRetry)
		}
		if maintenance {
			time.Sleep(25 * time.Millisecond)
		} else {
			time.Sleep(pollInterval)
		}
	}
}

func runAsService() error {
	if runtimeUnsupported() {
		return errors.New("required Windows service APIs unavailable")
	}
	name, _ := syscall.UTF16PtrFromString(serviceName)
	table := []serviceTableEntry{
		{name: name, proc: syscall.NewCallback(serviceMain)},
		{},
	}
	r, _, e := procStartServiceCtrlDispatcherW.Call(uintptr(unsafe.Pointer(&table[0])))
	if r == 0 {
		return fmt.Errorf("StartServiceCtrlDispatcherW: %v", e)
	}
	return nil
}

func serviceMain(argc uintptr, argv uintptr) uintptr {
	name, _ := syscall.UTF16PtrFromString(serviceName)
	handler := syscall.NewCallback(serviceControlHandler)
	h, _, _ := procRegisterServiceCtrlHandlerExW.Call(uintptr(unsafe.Pointer(name)), handler, 0)
	if h == 0 {
		return 0
	}
	serviceStatusHandle = h
	reportServiceStatus(serviceStartPending, 0, 2000)
	owner, err := acquireGateOwner()
	if err != nil {
		logLine("service startup failed: %v", err)
		reportServiceStatus(serviceStopped, 0, 0)
		return 0
	}
	reportServiceStatus(serviceRunning, serviceAcceptStop|serviceAcceptShutdown, 0)
	serviceLoop()
	reportServiceStatus(serviceStopPending, 0, 500)
	syscall.CloseHandle(owner)
	reportServiceStatus(serviceStopped, 0, 0)
	return 0
}

func serviceControlHandler(control uintptr, eventType uintptr, eventData uintptr, context uintptr) uintptr {
	if uint32(control) == serviceControlStop || uint32(control) == serviceControlShutdown || uint32(control) == serviceStop || uint32(control) == serviceShutdown {
		stopOnce.Do(func() { close(stopCh) })
	}
	return 0
}

func reportServiceStatus(state uint32, accepted uint32, waitHint uint32) {
	if serviceStatusHandle == 0 {
		return
	}
	st := serviceStatus{
		serviceType:      serviceWin32OwnProcess,
		currentState:     state,
		controlsAccepted: accepted,
		waitHint:         waitHint,
	}
	procSetServiceStatus.Call(serviceStatusHandle, uintptr(unsafe.Pointer(&st)))
}
