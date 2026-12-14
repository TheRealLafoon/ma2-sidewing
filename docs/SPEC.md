# MA2 Step Sequencer — Spécification v1 (rév. 2 : l'app est l'horloge maître)

> Application externe qui pilote un step sequencer sur grandMA2 onPC 3.9.60 via Telnet.
> **Principe : l'app est l'horloge.** Elle garde le pattern, calcule le temps de chaque step et envoie à la console, au bon moment, la commande du step (`Go Executor 1.2`…). La MA ne fait qu'exécuter : aucune sequence de séquenceur, aucune CMD de cue, aucun dummy, aucun remote input.

---

## 0. Pourquoi ce choix (mesures du 2026-11-07)

| Approche testée | Résultat |
|---|---|
| Remote input + dimmers dummy (ancien système) | Les actions déclenchées effaçaient la ligne de commande de l'opérateur |
| Sequences pilotées par la MA (CMD de cues, `Trig=BPM`, chaser) | La MA arrondit **chaque durée de step au frame de 1/30 s** et l'erreur s'accumule : 120 BPM demandés → **112,5** (régulier) ou **128,57** (swing 66 %). Seuls quelques tempos sont justes (150, 112,5, 90…). Impossible de suivre un morceau. |
| Timecode / XML | Import XML en live jugé trop risqué |
| **App = horloge, une commande Telnet par step** | **122 et 123 BPM exacts.** 1 599 commandes en 2 min, 0 perdue, latence d'écho moyenne 1,3 ms (max 10,5 ms), erreur d'ordonnanceur < 0,1 ms. Sur *The Biggest Heart* (123 BPM), quasi en phase sur 2 min sans aucune synchro. |

Autres avantages : un step vide ou une track muette n'envoie **rien**. Il n'y a donc aucune sequence qui boucle pour rien sur la console, et le flux d'échos ne contient que les steps réellement joués.

La sortie de la MA reste rythmée au frame (≈ ±17 ms de flottement par step), mais **rien ne s'accumule** : le tempo moyen est exactement celui de l'app.

Outils de mesure : `tools/play_test.py` (approche retenue), `tools/measure_tempo.py` (mesure des approches MA-horloge).

---

## 1. Objectifs v1

| Inclus | Exclu (v2+) |
|---|---|
| Grille 4 tracks × 16 steps, édition au doigt | Détection des temps dans l'audio (tempo + phase auto) |
| Choix de l'executor cible + action par step | Sauvegarde / rappel de patterns (JSON) |
| Mute / solo par track | Nombre de tracks / steps variable, résolutions différentes |
| BPM (au 0,01) + nudge + tap tempo | Plusieurs commandes par step |
| Swing global | Swing par track, probabilité / conditions par step |
| Play / Stop, **Resync sur le 1** | |
| Tête de lecture live | |

---

## 2. Architecture

```
┌──────────────┐  WebSocket   ┌────────────────────────────────┐   Telnet :30000     ┌─────────────┐
│ Tablette /   │ ◄──────────► │ Serveur Python (asyncio)       │ ──── play ────────► │ grandMA2    │
│ téléphone    │   (LAN)      │ sur le PC onPC                 │ ◄─── control ─────► │ onPC        │
│ (UI web)     │              │  ├─ modèle du pattern          │                     │             │
└──────────────┘              │  ├─ ordonnanceur (thread)      │                     └─────────────┘
                              │  └─ file de commandes control  │
                              └────────────────────────────────┘
```

- **Serveur** : Python 3.12+, `aiohttp` (HTTP + WebSocket). Il sert l'UI (fichiers statiques), expose une API WebSocket et tourne de préférence sur le même PC que onPC (latence réseau nulle). Le code est multiplateforme : il peut tourner sur Linux, idéalement relié **par câble**. Python facilite aussi la v2 (détection de tempo avec `aubio`, `madmom` ou `BeatNet`).
- **UI** : page web mobile-first (rien à installer sur la tablette). Plusieurs clients peuvent se connecter en même temps et voient le même état.
- **Source de vérité** : tout l'état (pattern, tempo, swing, mutes) vit dans le serveur. La console n'en garde aucune trace.

### 2.1 Deux sessions Telnet

Chaque session reçoit l'écho de **toutes** les commandes exécutées sur la console, y compris celles des autres sessions et de l'opérateur (`Executing : Go Executor 1.2`, `Realtime: Go Executor 1.101`…). Chaque session doit donc lire sa socket **en continu**.

| Session | Rôle | Règles |
|---|---|---|
| **play** | Envoie les commandes de steps, et rien d'autre | Écriture non bloquante, jamais d'attente de réponse avant le step suivant. Le lecteur associe les échos `Executing : …` aux envois pour mesurer la latence. |
| **control** | Requêtes et découverte (`List Executor`…), commandes ponctuelles | File FIFO, une commande à la fois, attend le prompt `[...]>`, ignore les lignes d'écho étrangères |

- Login : `login "<user>" "<password>"` (configurable). Un user dédié, par exemple `seq`, est recommandé pour ne jamais toucher le programmer de l'opérateur.
- Le flux contient des **codes ANSI** (`\x1b[32m…`) et des négociations Telnet IAC : il faut nettoyer les deux avant de parser (voir `tools/play_test.py`).
- Reconnexion automatique avec backoff (1 s → 10 s). L'état de connexion est affiché dans l'UI.
- ⚠️ **Conséquence** : si l'app ou la session play tombe, la séquence s'arrête (la console ne joue plus rien toute seule).

---

## 3. Prérequis côté show

Seulement les **executors cibles** : sequences, chases, effets, etc., que les steps déclenchent. Rien d'autre à créer.

> Les objets du prototype (Seq 100 à 104, Exec 1.11 à 1.15, Macros 1 et 2) ne servent plus. Ils peuvent être supprimés.

---

## 4. Ordonnanceur (cœur de l'app)

- Il tourne dans un **thread dédié**, avec une socket Telnet bloquante, pour que la boucle asyncio (WebSocket, UI) ne le retarde pas.
- **Grille absolue** : l'instant de chaque step est calculé depuis une origine `t0`, `t(n) = t0 + Σ durées des steps précédents`, jamais à partir de « maintenant ». Le retard d'un step ne se propage donc pas aux suivants.
- **Attente précise** : `time.sleep` jusqu'à environ 2 ms avant l'échéance, puis attente active sur `time.perf_counter()`. Objectif : erreur d'envoi inférieure à 1 ms (mesuré à moins de 0,1 ms).
- Durées des steps (doubles croches), swing `s` ∈ [0,50 ; 0,75] :
  - steps impairs (1, 3, …, 15, sur le temps et la croche) : `2 × (60 / bpm / 4) × s`
  - steps pairs : `2 × (60 / bpm / 4) × (1 − s)`
- **Changement de BPM ou de swing** : il s'applique à partir du step suivant. On recalcule `t0` pour que le step courant reste ancré, sans saut de phase.
- **Tous les envois d'un step partent dans un seul `write()`**, une ligne par commande.
- **Pas de rattrapage en rafale** : si l'app a pris du retard (PC gelé), les steps en retard de plus de 50 ms sont sautés et la grille est conservée. Le serveur compte les steps sautés et les affiche.
- **Track muette ou en solo exclu** : ses commandes ne sont simplement pas envoyées. La position continue d'avancer, donc la track reste en phase.

### 4.1 Contrôles de tempo et de phase

| Contrôle | Effet |
|---|---|
| BPM | 20 à 300, pas de 0,01 (pas de limite côté MA) |
| Nudge − / + | Pendant l'appui, tempo × 0,98 ou × 1,02 pour rattraper la phase à l'oreille, puis retour au BPM réglé |
| Tap tempo | Moyenne des 4 à 8 derniers taps |
| **Resync sur le 1** | Le prochain step 1 part à l'instant du tap (`t0` = instant du tap) |
| Play / Stop | Démarre au step 1 / arrête l'envoi (aucune commande `Off` automatique en v1) |

---

## 5. Modèle de données

```ts
type Action = "go" | "goback" | "goto" | "toggle" | "on" | "off" | "top";

interface StepTarget {
  exec: string;        // "1.2"
  action: Action;
  cue?: number;        // requis si action = "goto"
}

interface Step {
  active: boolean;
  target: StepTarget | null;   // conservé quand active = false
}

interface Track {
  index: number;       // 1..4
  name: string;
  muted: boolean;
  soloed: boolean;
  defaultTarget: StepTarget | null;  // proposée quand on active un step sans cible
  steps: Step[];       // 16
}

interface State {
  bpm: number;
  swing: number;             // 0.50 .. 0.75, global
  playing: boolean;
  position: number | null;   // step courant 1..16
  tracks: Track[];
  executors: ExecutorInfo[]; // découverte, pour le sélecteur de cible
  connection: { play: boolean; control: boolean };
  stats: { latencyP99Ms: number; skippedSteps: number };
}

interface ExecutorInfo { exec: string; name: string; sequence: number | null; }
```

Mute effectif d'une track = `muted || (anySolo && !soloed)`.

---

## 6. Commandes Telnet

### 6.1 Actions de step (session play)

| Action | Commande |
|---|---|
| go | `Go Executor {exec}` |
| goback | `GoBack Executor {exec}` |
| goto | `Goto Executor {exec} Cue {cue}` |
| toggle | `Toggle Executor {exec}` |
| on / off | `On Executor {exec}` / `Off Executor {exec}` |
| top | `Top Executor {exec}` |

> Flash est exclu (il faudrait le relâcher). On peut l'émuler par `on` sur un step et `off` sur un step suivant.

### 6.2 Découverte des executors (session control)

`List Executor 1.1 Thru 1.100` → une ligne par executor :

```
Exec 1.2  No.=1.2 Name=Pulse Vert Sequence=Seq 2(3) ...
```

Regex : `/^Exec (\d+\.\d+)\s+No\.=\S+ Name=(.*?) Sequence=(?:Seq (\d+)|\S+)/`. La liste est rafraîchie à la connexion et sur demande (bouton dans l'UI). La page à scanner est configurable.

---

## 7. Tête de lecture

Elle vient directement de l'ordonnanceur, donc elle est exacte. Le serveur diffuse `{ position, t }` à chaque step. Le client l'affiche avec une avance égale à la latence WebSocket mesurée (ping), pour que l'affichage colle aux lumières.

---

## 8. Interface (tablette / téléphone, mobile-first)

```
┌──────────────────────────────────────────────────────────────────────┐
│ ● MA  [▶][■]  BPM [123.00] [−][+] [TAP]  Swing ───●── 50%  [RESYNC 1]│
├──────────────────────────────────────────────────────────────────────┤
│ T1 Kick   [M][S] │ ■ □ □ □ ■ □ □ □ ■ □ □ □ ■ □ □ □                  │
│ T2 Snare  [M][S] │ □ □ □ □ ■ □ □ □ □ □ □ □ ■ □ □ □                  │
│ T3 Hat    [M][S] │ □ □ ■ □ □ □ ■ □ □ □ ■ □ □ □ □ □                  │
│ T4 Sweep  [M][S] │ ■ ■ ■ ■ ■ ■ ■ ■ ■ ■ ■ ■ ■ ■ ■ ■                  │
│                  │         ▲ tête de lecture                        │
└──────────────────────────────────────────────────────────────────────┘
```

- **Tap** sur un step : active ou désactive (avec la cible du step, sinon la cible par défaut de la track).
- **Appui long** sur un step : panneau de cible (liste des executors avec nom et numéro, action, cue si goto).
- **Appui long** sur l'en-tête de track : nom, cible par défaut.
- **Mode pinceau** : glisser sur une rangée peint ou efface plusieurs steps, selon l'état du premier step touché.
- Steps groupés visuellement par 4 (un temps). Cibles tactiles d'au moins 44 px. En portrait sur téléphone : la grille défile horizontalement, en-têtes figés.
- **RESYNC 1** et **TAP** sont de gros boutons, faciles à frapper en rythme.
- Les éditions sont instantanées : un changement s'applique au prochain passage du step, sans aller-retour avec la console.

---

## 9. Protocole WebSocket (client ↔ serveur)

Client → serveur :

```jsonc
{ "type": "setStep",   "track": 1, "step": 5, "active": true, "target": { "exec": "1.2", "action": "go" } }
{ "type": "paint",     "track": 1, "steps": [1,5,9,13], "active": true }
{ "type": "setMute",   "track": 2, "muted": true }
{ "type": "setSolo",   "track": 3, "soloed": true }
{ "type": "setBpm",    "bpm": 123.0 }
{ "type": "nudge",     "dir": 1, "active": true }      // relâché : active=false
{ "type": "tap" }
{ "type": "resync" }
{ "type": "setSwing",  "swing": 0.6 }
{ "type": "transport", "play": true }
{ "type": "refreshExecutors" }
{ "type": "ping", "t": 123456 }
```

Serveur → client : `{ "type": "state", ... }` complet à la connexion, puis des deltas (`step`, `track`, `bpm`, `swing`, `position`, `connection`, `stats`, `error`, `pong`).

---

## 10. Pièges connus

- Échos sur toutes les sessions : chaque session doit être lue en continu, sinon les réponses se perdent et les commandes expirent.
- **Une session non lue bloque toute la console** (reproduit le 2026-11-07 avec `tools/freeze_test.py`) : un client Telnet connecté qui ne lit pas finit par remplir son tampon TCP (~50 Ko d'échos, soit environ 2 min à 123 BPM avec un petit tampon). La console cesse alors d'envoyer les échos à **toutes** les sessions et l'interface se fige. À la fermeture, la console a coupé la session de test (reset). Règle : pendant la lecture, aucun autre client Telnet inactif ne doit rester connecté (fermer Claude Code / le MCP gma2, ou utiliser un client qui vide sa socket en continu).
- Codes ANSI et IAC dans le flux : les nettoyer avant de parser.
- Détection audio de la MA approximative : *The Biggest Heart* a été détecté à 122 alors qu'il est à 123 (Beatport). Il faut entrer le BPM réel du morceau, puis affiner avec le nudge.
- Ne pas envoyer `ClearAll` ni aucune commande qui touche le programmer depuis la session play.
- Ordonnanceur : toujours sur la grille absolue, jamais un simple `sleep(durée)` en boucle.

---

## 11. Critères d'acceptation v1

1. Pendant la lecture, un keyword tapé sur la console **reste** dans la ligne de commande de l'opérateur. ⚠️ À confirmer : ce test n'a pas encore été fait avec les commandes envoyées par l'app.
2. Tapper un step sur la tablette → la lumière joue au prochain passage du step.
3. À 123 BPM sur un morceau à 123 BPM, après un Resync, la phase tient au moins 2 minutes à l'oreille.
4. Changer le BPM de 60 à 180 en cours de lecture ne provoque ni saut de phase ni rafale de commandes.
5. Swing de 50 % à 75 % : visible, le step 1 reste sur le temps.
6. Mute puis unmute d'une track : elle reprend en phase.
7. La tablette perd le Wi-Fi : la séquence continue (le serveur reste l'horloge). À la reconnexion, l'UI retrouve l'état.
8. Redémarrage d'onPC : le serveur se reconnecte seul et reprend la lecture si elle était active.
9. Statistiques affichées : latence p99 sous 15 ms, aucun step sauté en conditions normales.

---

## 12. Questions ouvertes

- Faut-il un `Off` des executors cibles au Stop ?
- v2, détection audio : l'app reçoit l'audio (entrée de la carte son), détecte les temps et le premier temps de la mesure, puis ajuste tempo et phase automatiquement.
- Swing par track : facile maintenant (c'est un simple calcul dans l'app). Faut-il l'ajouter en v1 ?
- Couleur des steps : lire l'appearance des executors cibles ?
