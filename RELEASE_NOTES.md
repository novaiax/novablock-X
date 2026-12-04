# NovaBlock v1.0.45

- Un compteur de jours et un grand bouton **RESET** permettent de déclarer un échec à la date choisie : aujourd’hui par défaut, ou une date antérieure. Annuler conserve le compteur.
- L’historique conserve chaque échec avec son jour exact, sa date en français et la durée de la série précédente. Les vues **Mois / Année** filtrent ensemble les statistiques, les dates et le graphique.
- La courbe cumulée monte à chaque échec et reste horizontale entre deux échecs. Les statistiques distinguent la meilleure série de la période et le record global.
- Après validation d’un RESET, un popup triste animé affiche **« Tu as perdu. »**. Le compteur continue tant qu’aucun RESET n’est validé.

# NovaBlock v1.0.44

- NovaBlock retire son ancienne liste volumineuse du fichier `hosts` et supprime le cache et le téléchargement qui la recréaient.
- La liste locale conserve les blocages intégrés et les redirections SafeSearch. Le DNS familial assure le filtrage général et les sites personnalisés restent gérés par les popups.
- Les entrées `hosts` externes à NovaBlock sont conservées lors de la migration, y compris sur Windows en français.
- L’installateur attend que Windows libère l’ancien exécutable après l’arrêt de NovaBlock, puis réessaie le remplacement pendant que le relais de surveillance reste actif.

# NovaBlock v1.0.43

- Au démarrage, une réponse DNS indisponible ne déclenche plus de réécriture si le filtrage local est présent. La surveillance corrige toujours les écarts DNS confirmés.
- Si la correction du DNS échoue, NovaBlock réessaie au contrôle suivant sans redémarrer le service DNS de Windows.
- Le service de récupération applique ses commandes de pare-feu dans l’ordre et réessaie si Windows refuse une opération. Il retire le blocage réseau temporaire après avoir vérifié que NovaBlock est de nouveau actif.
- Après une mise à jour confirmée, NovaBlock installe le composant de récupération livré avec la nouvelle version une fois le relais temporaire arrêté.

# NovaBlock v1.0.42

Un seul `NovaBlock.exe` réunit l’interface, le moteur de blocage et le mécanisme de récupération. Ouvre-le et choisis **Installer** ou **Mettre à jour**. Sur un PC déjà équipé, NovaBlock se relance en conservant les réglages et les contacts de confiance.

- Le popup se ferme si la fenêtre Chrome qui l’a déclenché est déjà fermée. Le raccourci de fermeture reste limité à la fenêtre au premier plan.
- La mise à jour maintient la confirmation de démarrage tant que la surveillance fonctionne. Un nettoyage retardé ne remet plus en cause une relance déjà confirmée.

## NovaBlock v1.0.41

Ouvre **NovaBlock.exe** et choisis **Installer** ou **Mettre à jour**. La nouvelle version s’applique dès la relance de NovaBlock, sans redémarrage de Windows.

Tes réglages et tes contacts de confiance sont conservés. Une surveillance temporaire maintient le blocage pendant la relance. La publication manuelle utilise le paquet testé par GitHub Actions.

## Versions précédentes

### NovaBlock v1.0.40

Un seul exécutable pour installer NovaBlock ou préparer une mise à jour. Il embarque le composant de récupération. Sur une installation existante dans un emplacement protégé, le remplacement s’effectue au prochain redémarrage normal de Windows.

L’écran principal, l’assistant et les alertes adoptent la nouvelle interface et le logo rouge de NovaBlock.

# NovaBlock v1.0.39

- L’écran principal affiche l’adresse du contact principal et celle du contact de secours.
- Chaque contact enregistré peut recevoir le code lors d’une demande de déblocage. Le code en cours reste requis pour modifier les contacts.
- La mise à jour conserve les réglages de chaque PC. Les contacts peuvent être configurés séparément sur chaque installation Windows.
- Les libellés de l’interface et les e-mails concernés ont été simplifiés.

# NovaBlock v1.0.38 — contrôle du pare-feu indépendant de la langue

Sur certains PC, un ancien binaire pouvait chercher `Enabled: Yes` dans la sortie de Windows et conclure que les règles manquaient quand le système affichait `Activé : Oui`. Il recréait alors les 78 règles à chaque cycle de surveillance.

- Le contrôle utilise les propriétés du pare-feu Windows. Il reconnaît les différentes écritures d’une même adresse IPv4 ou IPv6, sans accepter une plage plus large.
- L’autotest de l’exécutable vérifie que les 78 règles actives sont reconnues sans lancer de commande, et qu’une règle manquante reste détectée.
- Le DNS Family, le jeu de 78 règles et la couche de récupération restent les mêmes.

# NovaBlock v1.0.37 — relance locale et audit de protection

La mise à jour se fait toujours avec un seul fichier à télécharger : `update.bat`. Les 17 sites popup par défaut, hors Reddit, et les 78 règles DoH requises sont conservés depuis la v1.0.36.

## Relance et incident Defender

- `NovaBlock.exe` embarque un petit relais local au nom de processus neutre. Il tourne dans la session utilisateur, reçoit la même protection de processus que le cœur, vérifie l'identité du processus principal, ferme les fenêtres de navigateurs reconnues pendant son absence et demande aussitôt sa relance. Le lancement direct évite le délai d'appel à la tâche planifiée dans le cas courant.
- Les métadonnées visibles du service de récupération portent aussi un intitulé neutre. L'updater vérifie toujours le service et son heartbeat.
- Le PC de référence a subi une mise en quarantaine de l'ancien binaire du service par Microsoft Defender. Les nouveaux candidats ont passé une analyse ciblée locale, mais une analyse statique ne prouve pas que Defender ne réagira pas à leur comportement après installation. Aucune exclusion antivirus générale n'est installée par cette release.
- Le journal distingue désormais l'absence du processus, son retour et l'apparition de l'icône. L'objectif de deux secondes pour l'icône doit être mesuré après installation sur l'appareil concerné.

## Résistance aux états dégradés

- Une configuration illisible ou disparue ne redevient pas une installation neuve si des traces du filtre sont présentes. Les changements sensibles sont alors refusés et le filtre reste actif.
- Le dossier de données et ses fichiers existants reçoivent des permissions réservées aux administrateurs et à Windows. La correction ne suit pas les liens qui sortent de ce dossier.
- Les tâches de démarrage sont contrôlées avant réparation ; un démarrage sain ne les réécrit plus systématiquement. Le contrôle se fait après le lancement de l'icône.
- Le remplacement du binaire de récupération conserve l'ancien fichier si Windows refuse le nouveau. Un échec de mise à jour indique séparément le résultat de la restauration et la demande de relance.
- Le déblocage temporaire, la validité du code et les sept jours de désinstallation s'appuient sur une heure HTTPS validée. Si cette heure devient indisponible, ces actions sensibles restent verrouillées.

## Navigateurs et popups

- UC Browser est couvert par ses processus connus, son chemin d'installation et le titre de sa fenêtre. Le relais local couvre aussi ses fenêtres pendant une interruption du cœur.
- La surveillance reconnaît davantage de navigateurs par leur barre d'adresse et maintient le popup lorsque la fermeture de l'onglet n'est pas confirmée. Le contrôle des politiques couvre chaque navigateur géré.

## Validation et limites

Les tests Python, Go, l'analyse PowerShell et l'autotest de l'EXE empaqueté sont les portes de publication du workflow Windows. Les tests UC Browser actuels simulent ses comportements : UC Browser n'est pas installé sur le PC de référence et le portable signalé n'est pas accessible ici. La vitesse réelle de retour de l'icône et la stabilité du service sous Defender restent à confirmer sur ces appareils.

La publication manuelle de la release se fait depuis `main` après la réussite de ces contrôles automatisés.

Cette release n'ajoute aucune modification DNS ou pare-feu. L'updater conserve les vérifications et réparations de la v1.0.36 ; les changements DNS/pare-feu issus de l'audit feront l'objet d'une décision séparée.
