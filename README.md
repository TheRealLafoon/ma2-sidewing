# MA2 SideWing

Une « wing » logicielle pour **grandMA2** (console ou onPC) : des outils qui manquent à la
console, dans un navigateur (PC, tablette, téléphone), reliés à la MA par **Telnet** sur le
réseau. Aucun plugin ni fichier à installer dans le show.

| Outil | Adresse | À quoi ça sert |
|---|---|---|
| Séquenceur pas-à-pas | `/` | Grille 16 steps qui déclenche des executors en rythme (Go, Goto, Flash, Temp…), avec tap tempo, swing, mute/solo |
| Éditeur de timecode | `/tc` | Placer des événements sur une ligne de temps (avec une piste audio de référence), puis les envoyer dans un timecode de la console |
| Éditeur de séquences | `/seq` | Voir et modifier les cues d'une séquence en tableau, sans pop-up ; supprimer des cues ; construire des commandes |
| Éditeur de macros | `/macros` | Voir et modifier les lignes des macros en tableau |

> État : outil personnel, testé sur grandMA2 onPC 3.9.60. La lecture des séquences et des
> macros n'utilise que des commandes `List`, donc doit fonctionner de la même façon sur une
> vraie console, mais ce n'est pas encore vérifié.

## Comment ça marche

```
navigateur(s) ──WebSocket──► serveur Python (ce dépôt) ──Telnet :30000──► grandMA2
```

- Le serveur ouvre **deux sessions Telnet** : `play` n'envoie que les commandes du séquenceur
  (au step près, sans jamais attendre), `control` fait tout le reste (lectures `List`,
  modifications `Assign`/`Label`, envois de timecode), une commande à la fois.
- Pour le séquenceur, **l'app est l'horloge** : elle calcule le moment de chaque step et
  envoie `Go Executor 1.2` à cet instant. La console ne fait qu'exécuter. Pourquoi ce choix,
  mesures à l'appui : [docs/SPEC.md](docs/SPEC.md).
- Les éditeurs lisent la console avec des `List …` et écrivent avec des commandes ordinaires
  (`Assign Sequence 3 Cue 2 /fade=4`, `Label …`). Une modification n'envoie que sa propre
  commande, pas de relecture.
- La console renvoie à chaque session l'écho de **toutes** les commandes exécutées
  (`Executing : …`), y compris celles de l'opérateur. L'app s'en sert pour savoir qu'une
  séquence a été modifiée ailleurs.
- Plusieurs navigateurs peuvent être ouverts en même temps : ils voient le même état.

## À savoir avant de l'utiliser

- **Tout se passe sur le show en cours.** Les modifications sont immédiates, comme si elles
  étaient tapées à la console. Fais tes essais sur une copie du show.
- **Le programmeur est partagé** : une session Telnet utilise le même programmeur que le poste
  sur lequel le user est connecté. Un `ClearAll` envoyé depuis l'app vide celui de l'opérateur.
  Un user Telnet dédié évite de toucher au programmeur de l'opérateur.
- **Ne laisse aucun autre client Telnet inactif connecté** pendant la lecture du séquenceur
  (par exemple un serveur MCP). Une session qui ne lit pas les échos finit par figer toute la
  console après environ 2 minutes (voir [docs/SPEC.md](docs/SPEC.md) §10).
- Si l'app s'arrête, le séquenceur s'arrête : la console ne joue rien toute seule. Les timecodes
  envoyés, eux, restent dans la console.
- Chaque commande de l'app apparaît dans le feedback de la console (`Executing : …`). C'est
  normal, et regrouper les commandes ne réduit pas ces lignes.

## Préparer la console

1. **Activer Telnet** : `Setup` › `Console` › `Global Settings` › `Telnet` = *Login Enabled*.
   Le port est 30000.
2. **Créer un user** pour l'app (`Setup` › `Console` › `User & Profiles`) avec un mot de passe.
   L'éditeur de timecode a besoin d'un user autorisé à exécuter du Lua : `guest` ne l'est pas.
3. Le PC qui fait tourner l'app doit joindre la console sur le réseau (même PC pour onPC :
   hôte `127.0.0.1`). Un câble est préférable au Wi-Fi pour le séquenceur.

## Installation

Python 3.12 ou plus récent.

```bash
py -3 -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
copy config.example.json config.json
```

Puis renseigne `config.json` :

| Clé | Rôle |
|---|---|
| `ma2.host`, `ma2.port` | Adresse de la console (port Telnet 30000) |
| `ma2.user`, `ma2.password` | User Telnet créé plus haut. Ce fichier n'est pas versionné (`.gitignore`) |
| `web.host`, `web.port` | Interface web : `0.0.0.0` pour l'ouvrir aux tablettes du réseau, port 8765 par défaut |
| `tracks` | Nombre de pistes du séquenceur |
| `executor_scan` | Plage d'executors lue pour les menus (`1.1 Thru 1.100`) |
| `state_file`, `timecode_file` | Fichiers où l'app garde son état |

## Lancer

```bash
.venv\Scripts\python run.py
```

Ouvre ensuite `http://<ip-du-pc>:8765/` sur ce PC ou sur une tablette du même réseau. La
pastille en haut à gauche est verte quand les deux sessions Telnet sont connectées. Les liens
en haut de chaque page passent d'un outil à l'autre.

Fichiers créés à côté de `config.json` (non versionnés) : `state.json` (pattern, tempo),
`timecode.json` (document de timecode), `audio/` (fichiers audio de référence),
`templates.json` (modèles de commandes, optionnel).

## Les outils

### Séquenceur pas-à-pas

| Geste | Effet |
|---|---|
| Toucher le nom d'une track | Nom et cible par défaut (executor + action) |
| Tap sur un step | Active / désactive (avec sa cible, sinon la cible par défaut) |
| Appui long sur un step | Choisir sa cible (executor, action, cue) |
| Action Flash / Temp | Maintenue : envoie `Flash Executor X` au step, puis `Flash Off Executor X` au premier step suivant de la piste qui ne la tient plus (deux steps Flash d'affilée = un seul appui long). Stop relâche tout |
| 🖌 (ou touche B), puis clic / glisser sur une rangée | Remet les steps touchés à la cible par défaut de la piste, sans changer leur état ; Échap pour quitter. Un coin blanc marque les steps dont la cible n'est pas celle par défaut |
| Glisser sur une rangée | Pinceau : peint ou efface plusieurs steps |
| M / S | Mute / solo (la track reste en phase) |
| − / + (maintenus) | Nudge −2 % / +2 % le temps de l'appui |
| TAP | Tap tempo |
| RESYNC 1 | Le step 1 repart à l'instant du tap (à frapper sur le 1 de la musique) |
| ⟳ | Relire la liste des executors |
| Clavier | Espace = play/stop, `r` = resync, `t` = tap |

L'état (pattern, BPM, swing) est sauvegardé automatiquement dans `state.json`.

### Éditeur de timecode (`/tc`)

Outil indépendant du séquenceur : on édite un timecode, puis on l'envoie dans la console, qui le joue seule.

| Geste | Effet |
|---|---|
| Clic dans une piste | Ajoute un point (calé sur la grille, même action que le point précédent) |
| Glisser un point | Le déplace (magnétisme selon « Grille ») |
| Clic sur un point | L'édite en bas : temps, action, cue |
| Suppr / Échap | Supprime le point sélectionné / désélectionne |
| + / − | Zoom |
| Shift + molette sur la règle | Zoom horizontal autour du pointeur |
| + Track | Ajoute une piste pour un executor |
| F+ (sur une track) | Ajoute une courbe de fader : Master, Rate, Speed ou Temp |
| Clic / glisser dans une courbe | Ajoute / déplace un point (temps et niveau) ; la console fait une rampe entre les points |
| Nouveau | Document vide sur le premier timecode libre de la console (créé au premier envoi) |
| Charger | Remplace le document par le timecode N de la console |
| Envoyer | Écrit le document dans le timecode N (écrase son contenu) |

#### Piste audio de référence

**♪ Audio…** importe un fichier (wav, mp3, flac, ogg, m4a…). Il est stocké sur le serveur (dossier `audio/`) et affiché sous les tracks. La console n'en sait rien : il ne sert qu'à placer les points.

| Geste | Effet |
|---|---|
| Clic sur un marqueur gris | Garde cette suggestion de transitoire : elle devient jaune |
| Clic sur un marqueur jaune | Le retire |
| Double-clic dans le vide | Ajoute un marqueur jaune à la main |
| Curseur (en-tête de la piste) | Sensibilité : plus ou moins de suggestions |
| Début | Position du début du fichier sur le timecode (s) |
| ▶ ou Espace | Lit / met en pause l'audio (dans le navigateur ; rien n'est envoyé à la console) |
| Clic sur la règle | Place la tête de lecture |

Chaque marqueur jaune trace un guide sur toutes les tracks, et les points s'y aimantent (à 8 px près) en priorité sur la grille. Les marqueurs sont enregistrés avec le document (`timecode.json`), pas dans la console.

- La case TC est verte quand ce timecode n'existe pas encore dans la console : l'envoi le créera.
- Le BPM et « 1 @ » (temps de la mesure 1) ne servent qu'à la grille. Ils ne sont pas envoyés à la console.
- La console stocke les temps en images de 1/30 s : chaque point est arrondi à l'image la plus proche, sans erreur cumulée.
- Actions disponibles : celles que l'import de la console accepte (Go, Go Back, Goto, Toggle, On, Off, Top, Pause, Kill, Fix, Rate1, Flash On, Temp, Swop, Learn, Select, Load). Goto et Load demandent un cue.
- Le transfert passe **uniquement par Telnet** : l'app fait écrire et relire le XML par la console elle-même avec des commandes `Lua` (voir `seq/ma_files.py`), puis utilise `Export`/`Import`. Ça fonctionne avec une vraie console, sans clé USB ni accès à son disque.
- Le user Telnet de l'app doit avoir le droit d'exécuter du Lua (`guest` ne l'a pas). Sur une vraie console, l'export/import doit viser le disque interne (lecteur sélectionné).
- Le document est sauvegardé dans `timecode.json`.

### Éditeur de séquences (`/seq`)

- Liste les séquences de la console (`List Sequence`) avec leur executor, affiche les cues
  façon « Sequence Content » et permet de modifier Nom, Trig, TrigTime, Fade, Delay,
  OutFade/OutDelay (vide = « In »), Snap, CMD Delay, CMD, Info et Mode directement dans le
  tableau, sans pop-up. Une valeur modifiée s'applique à toutes les cues sélectionnées
  (clic sur le n°, Maj = plage, Ctrl = ajouter).
- Lecture en Telnet pur (`List Sequence S Cue` + `List Sequence S Cue Thru Part 0`), sans Lua
  ni fichier : fonctionne pareil sur console et onPC. Écriture par `Assign … /fade=` et `Label`.
- Constructeur de commandes : modèles avec champs `{exec}`, `{seq}`, `{cue}`, `{macro}` (menus
  déroulants remplis par la console ; `{cue}` suit l'executor ou la séquence choisie) et champs
  libres (`{nom}`…). « Envoyer » exécute, « → CMD » écrit la commande dans les cues sélectionnées.
- Modèles personnalisés : créer `templates.json` à côté de `config.json`, par exemple
  `[{"name": "Goto cue", "cmd": "Goto Cue {cue} Executor {exec}"}]` (remplace la liste par défaut).
- Suppression de cues (Normal ou Cue only, fenêtre de confirmation) et bouton **Oops** : il
  utilise l'Oops de la session Telnet de l'app (propre à cette session, il n'annule jamais une
  action faite à la console) et vérifie la description de la console avant de confirmer.
- Modifications faites ailleurs : l'app lit l'écho « Executing : … » de la console. Une
  modification d'une séquence (GUI ou autre client) met un point sur la séquence et sur
  « Relire ». Avec « Suivi auto », l'app relit d'elle-même (ajoute des `List` dans le feedback
  de la console). Les modifications dans la fenêtre Sequence Content de la MA n'émettent
  qu'un `Edit Executor x` : l'app sait que la séquence a pu changer, pas quoi.
  Ces commandes de la MA (`Label` sans nom, `Edit …`) sont émises à l'OUVERTURE de la fenêtre,
  avant la saisie, et rien n'est émis à la fermeture. En Suivi auto, l'app les relit à la
  prochaine commande venant de la console (une fenêtre de saisie de la MA est modale : toute
  action suivante veut dire qu'elle est fermée) ou quand on revient sur l'app (focus, souris).
  Les commandes complètes sont relues tout de suite.

### Éditeur de macros (`/macros`)

Liste les macros (pool 1) et édite leurs lignes sur place, comme les cues de `/seq` :
commande, Wait (`Follow`, `Go` ou des secondes), Info et Off (ligne désactivée).
Une modification n'envoie que son `Assign Macro 1.M.L /…`. Sélection multiple par le n°
(Maj / Ctrl) : la valeur s'applique à toutes les lignes sélectionnées.

- **Nouvelle ligne** : champ en bas du tableau, Entrée = `Store Macro 1.M.L` + `Assign /cmd`
  (les lignes s'ajoutent à la fin).
- **Supprimer** (touche Suppr) : `Delete Macro 1.M.L`, de la dernière vers la première car la
  console renumérote les lignes suivantes. Pas d'Oops dans l'app.
- **Nom** : champ à côté du titre (`Label Macro M "nom"`). **+ Macro** crée une macro au premier
  numéro libre. **▶ Go** lance la macro (`Go Macro M`).
- Un `"` dans une commande devient `'` (impossible dans `/cmd="…"`).
- Pas de suivi auto : **Relire** après une modification faite à la console.

## Développement

```bash
.venv\Scripts\python -m pytest -q
```

Les tests n'ont pas besoin de console : les sorties `List` utilisées sont des captures réelles
(`tests/fixtures/`).

| Dossier / fichier | Contenu |
|---|---|
| `seq/server.py` | Serveur web, WebSocket, routage des messages |
| `seq/telnet.py` | Sessions Telnet (`play`, `control`), nettoyage ANSI, mesure de latence |
| `seq/scheduler.py`, `seq/model.py` | Horloge et pattern du séquenceur |
| `seq/timecode.py`, `seq/tc_console.py`, `seq/ma_files.py` | Timecode : modèle, export/import XML via la console |
| `seq/sequences.py`, `seq/macros.py` | Lecture des tableaux `List` et commandes d'édition |
| `web/` | Pages et scripts de l'interface (sans framework) |
| `tools/` | Scripts de mesure, voir ci-dessous |
| `docs/SPEC.md` | Conception du séquenceur, mesures et pièges connus de Telnet |

- `tools/play_test.py` : test de timing (l'app envoie un pattern fixe et mesure la latence d'écho).
- `tools/stress_test.py` : montée en charge (N commandes par step) ; mesuré le 2026-11-07 : 64 tracks à 123 BPM = 525 commandes/s, 0 perdue, p99 12 ms.
- `tools/freeze_test.py` : reproduit le gel provoqué par une session Telnet non lue.
- `tools/measure_tempo.py` : mesure du tempo réel des sequences jouées par la MA (approche abandonnée, voir [docs/SPEC.md](docs/SPEC.md) §0).

## Licence

[MIT](LICENSE).

grandMA2 est une marque de MA Lighting Technology GmbH. Ce projet n'est ni affilié ni approuvé par
MA Lighting.
