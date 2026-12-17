# Cahier des charges v2 — Plateforme de jeux PvP en ligne (Madagascar / Ariary)

17 déc. 2026 · @Zerofynx

## 1. Vision et positionnement

La plateforme propose 8 jeux compétitifs Player vs Player (PvP), sur web mobile d'abord. Les joueurs misent en Ariary (MGA) via Mobile Money. La communauté est intégrée au jeu. Le backend fait autorité sur tout : tirages, coups, chronos et gains.

**Public cible** : adultes de 18 ans et plus résidant à Madagascar, majoritairement sur smartphone Android d'entrée de gamme et en réseau 3G/4G instable.

**Différenciateurs :**

- **Fluidité** : l'application s'ouvre en moins de 3 s en 3G. Une partie démarre en 2 taps depuis le lobby. Le bouton Revanche relance la même table avec la même mise en un tap.
- **Double couche sociale** : un Chat Global, un chat par jeu (8 canaux) et un mini-chat de match. Ce dernier est désactivé au Poker pour limiter la collusion (voir section 10).
- **Transparence** : un ticket de confirmation est affiché avant chaque partie : mise, pot, commission en Ariary, gain net potentiel. Le hash de la graine du tirage est publié avant la partie et la graine après, pour qu'un joueur puisse vérifier l'équité (« provably fair »).
- **Mode Entraînement (0 Ar)** : disponible sur chaque jeu, contre d'autres joueurs ou contre un bot. Il ne rapporte ni points de classement ni progression de mission.
- **Jeu responsable** : limites de dépôt, pause et auto-exclusion accessibles depuis le profil.

**Noms des jeux** : les noms de marques tierces ne sont pas utilisés. « G Switch » devient Course Gravité, « Ludo King » devient Ludo. Les visuels sont originaux.

## 2. Cadre légal, KYC, LBC-FT et jeu responsable

Aucune mise réelle n'est ouverte au public avant validation juridique locale et obtention de l'autorisation requise pour les jeux d'argent à Madagascar. Le Loto et le Tsabo Sivy sont des jeux de hasard pur : ils relèvent très probablement de cette réglementation. Le développement peut avancer en parallèle, avec le mode Entraînement et des comptes de test.

**Vérification d'identité (KYC), par niveaux :**

| Niveau | Conditions | Droits |
| --- | --- | --- |
| N0 | Numéro de téléphone vérifié par OTP, âge déclaré ≥ 18 ans | Entraînement uniquement |
| N1 | N0 + nom complet + date de naissance + numéro Mobile Money au même nom | Dépôts et mises ; retraits jusqu'au plafond N1 (configurable) |
| N2 | N1 + photo de la CIN + selfie, validés par un admin | Retraits au-delà du plafond N1 |

**Lutte contre le blanchiment et le financement du terrorisme (LBC-FT) :**

- Un retrait ne peut aller que vers le numéro Mobile Money vérifié du compte.
- Un dépôt doit être misé au moins une fois (taux configurable, défaut 100 %) avant d'être retirable. Cela bloque le circuit « dépôt puis retrait immédiat ».
- Des alertes automatiques remontent vers l'admin : gros volumes, transferts répétés entre deux mêmes joueurs, retraits fractionnés.
- Les déclarations de soupçon vers la cellule de renseignement financier (SAMIFIN) suivent la procédure définie par le conseil juridique.
- Les données financières et KYC sont conservées selon la durée légale à confirmer.

**Jeu responsable (dans le profil) :**

- Limites de dépôt par jour, semaine et mois. Une baisse s'applique tout de suite ; une hausse après 24 h.
- Pause de 24 h, 7 j ou 30 j, et auto-exclusion de 6 mois ou plus, irrévocable pendant sa durée.
- Rappel de temps de jeu toutes les 60 min (configurable).
- Aucune annonce de gain publique dans le Chat Global pour un compte en pause ou auto-exclu.

**Données personnelles** : consentement explicite à l'inscription, droit d'accès et de suppression (hors données financières à conservation légale), CIN stockées chiffrées.

## 3. Règles communes à tous les jeux

Ces règles s'appliquent aux 8 jeux, sauf mention contraire dans la fiche du jeu. Toutes les valeurs sont stockées dans `game_configs.rules_json` et modifiables par l'admin. Une partie conserve la version des règles en vigueur à son démarrage.

**Cycle d'une partie :**

1. Le joueur choisit un jeu, un palier de mise et un format. Le ticket de confirmation s'affiche.
2. À la confirmation, la mise passe de `available_balance` à `locked_balance` (écriture `STAKE_LOCK`).
3. Le matchmaking remplit la table. Sans adversaire en 60 s (configurable), le joueur peut annuler : sa mise est libérée intégralement (`STAKE_REFUND`).
4. La partie démarre. Le serveur publie le hash de la graine aléatoire.
5. Fin de partie : le serveur calcule les gains, écrit les mouvements dans une seule transaction et publie la graine.
6. L'écran de résultat propose Revanche pendant 15 s.

**Temps de jeu** : chaque jeu a un délai par action (`turn_timeout_sec`). À expiration, le serveur joue l'action par défaut du jeu (passer, piocher, se coucher, poser le coup le plus faible). Après 3 timeouts consécutifs, le joueur est déclaré forfait.

**Déconnexion :**

- Le joueur dispose d'un délai de reconnexion de 30 s (configurable de 15 à 60 s). Pendant ce délai, son chrono continue et le serveur joue l'action par défaut quand son tour expire.
- À la reconnexion, le client reçoit l'état complet et le numéro de séquence courant (voir section 8).
- Au-delà du délai : forfait. Exceptions : en Loto, la grille est marquée automatiquement ; en Course Gravité, le coureur continue en ligne droite.

**Abandon volontaire** : traité comme une défaite. La mise est perdue et revient au pot.

**Forfait dans une partie à plus de 2 joueurs** : le joueur sort, sa mise reste dans le pot et la partie continue avec les autres.

**Annulation serveur** : en cas d'incident technique (crash, partie orpheline), toutes les mises sont remboursées sans commission (`STAKE_REFUND`) et l'incident est journalisé.

**Égalité** : chaque jeu définit sa règle (départage ou remboursement). Les parties nulles ne comptent ni pour les missions ni pour la condition de mise des bonus (voir section 7).

**Revanche** : elle reprend le même jeu, la même mise et les mêmes joueurs. Elle démarre quand tous acceptent dans les 15 s ; un nouveau ticket de confirmation est affiché si le solde a changé. Si un joueur refuse, les autres retournent au matchmaking du même palier.

**Mode Entraînement** : mêmes règles, mise 0 Ar, aucune écriture au grand livre. Si aucun joueur n'est trouvé en 10 s, un bot prend la place. Le bot est signalé par un badge et n'apparaît jamais dans les parties payantes.

## 4. Règles des jeux de cartes

Les trois jeux utilisent un jeu de 52 cartes mélangé côté serveur avec `secrets.SystemRandom().shuffle()`. Les cartes d'un joueur ne sont envoyées qu'à ce joueur ; les cartes adverses ne quittent le serveur qu'à l'abattage.

### 4.1 Tsabo Sivy

Le joueur dont le score est le plus proche de 9 remporte le pot. Une manche dure 15 à 45 s.

**Format** : duel 1v1 par défaut, table de 3 à 6 joueurs en option.

**Valeur des cartes** : As = 1 ; 2 à 9 = valeur faciale ; 10, Valet, Dame, Roi = 0. Le score est la somme des 3 cartes modulo 10. Exemple : 7 + 8 + Roi = 15, donc score 5.

**Déroulement (variante Classique, par défaut) :**

1. Chaque joueur reçoit 3 cartes face cachée, visibles par lui seul.
2. Phase d'échange, simultanée, 10 s : chaque joueur peut échanger une de ses cartes contre la carte du dessus de la pioche, ou garder sa main. Sans action, la main est gardée.
3. Abattage : toutes les mains sont révélées en même temps.

La variante Rapide supprime l'étape 2 : distribution puis abattage immédiat. L'échange est recommandé par défaut : il ajoute une décision au joueur sans allonger la manche.

**Mains spéciales** (option `special_hands`, activée par défaut, à valider avec la pratique locale) :

| Rang | Main | Exemple |
| --- | --- | --- |
| 1 | Brelan : 3 cartes de même rang | 7 – 7 – 7 |
| 2 | Trois figures : 3 cartes parmi Valet, Dame, Roi | V – D – R |
| 3 | Score 9 | 4 – 5 – 10 |
| 4 … 12 | Score 8, puis 7, … jusqu'à 0 | |

Entre deux brelans, le plus fort rang gagne (As fort).

**Égalité** : les joueurs à égalité jouent une mort subite. Chacun reçoit une carte ; la plus haute gagne (ordre As, Roi, Dame, Valet, 10 … 2). Après 3 morts subites encore à égalité, les mises des joueurs à égalité sont remboursées sans commission et la partie compte comme nulle.

### 4.2 Poker (Texas Hold'em, format Sit & Go)

Le Poker se joue en Sit & Go : chaque joueur paie le même droit d'entrée en Ariary et reçoit des jetons de tournoi sans valeur monétaire. La formule du pot de la section 7 s'applique donc sans side pot en Ariary.

**Format** : 2 à 6 joueurs. La table démarre quand elle est pleine.

**Tapis de départ** : 1 500 jetons par joueur.

**Structure des blinds** (niveau toutes les 3 min) : 10/20, 15/30, 25/50, 50/100, 75/150, 100/200, 150/300, 200/400, puis doublement à chaque niveau. Une ante égale à la petite blind s'ajoute à partir du niveau 4.

**Répartition du pot net :**

| Joueurs | 1er | 2e |
| --- | --- | --- |
| 2 à 3 | 100 % | — |
| 4 à 6 | 65 % | 35 % |

**Règles de jeu** : mains standard du Texas Hold'em (quinte flush royale → carte haute). Les side pots en jetons sont gérés normalement. Un jeton indivisible d'un pot partagé va au premier gagnant à gauche du bouton. En face-à-face, le bouton est petite blind. Limite : No-Limit.

**Chrono** : 15 s par décision, plus une réserve de 30 s par joueur pour tout le tournoi. À expiration : check si possible, sinon fold.

**Déconnexion** (dérogation à la section 3) : le joueur n'est pas déclaré forfait. Il est mis en « absent » : ses blinds sont prélevées et il se couche à chaque main jusqu'à son retour ou son élimination.

**Chat** : pas de mini-chat texte à la table, seulement des émoticônes prédéfinies.

### 4.3 Rami

Le premier joueur qui pose toutes ses cartes en combinaisons remporte le pot.

**Format** : 1v1 (1 jeu de 52 + 2 jokers) ou 3 à 4 joueurs (2 jeux de 52 + 4 jokers).

**Distribution** : 13 cartes par joueur. Une carte est retournée pour commencer la défausse ; le reste forme la pioche.

**Combinaisons valides :**

- **Brelan ou carré** : 3 ou 4 cartes de même rang et de couleurs (enseignes) toutes différentes.
- **Suite** : au moins 3 cartes consécutives de la même couleur. L'As est bas (A-2-3) ou haut (D-R-A), jamais les deux (R-A-2 interdit).
- **Joker** : remplace n'importe quelle carte, au plus 1 joker par combinaison. Un joueur ayant déjà ouvert peut reprendre un joker posé en le remplaçant par la carte exacte ; il doit le rejouer dans le même tour.

**Tour de jeu (30 s) :**

1. Piocher une carte : dans la pioche, ou la carte du dessus de la défausse. Une carte prise dans la défausse doit être posée dans une combinaison pendant ce tour.
2. Poser des combinaisons (optionnel). La première pose d'un joueur, appelée ouverture, doit totaliser au moins 51 points. Après l'ouverture, le joueur peut aussi compléter les combinaisons déjà posées par tous.
3. Défausser une carte.

**Action par défaut au timeout** : piocher dans la pioche puis défausser la carte piochée.

**Valeur des cartes** : As = 11 (1 dans A-2-3), figures = 10, autres = valeur faciale, joker = valeur de la carte remplacée.

**Fin de partie** : le joueur qui pose sa dernière carte (pose ou défausse finale) gagne la totalité du pot net. Les points de pénalité des perdants (cartes restantes ; joker = 20 ; joueur n'ayant pas ouvert = 100) servent au classement hebdomadaire, pas au calcul des gains.

**Pioche épuisée** : la défausse, sauf sa dernière carte, est mélangée et devient la pioche, une seule fois. Si la pioche s'épuise une seconde fois, le joueur avec le moins de pénalités gagne ; en cas d'égalité, le pot est partagé entre eux (section 7).

## 5. Règles des jeux de plateau

Les coups sont validés par le serveur ; le client ne fait qu'afficher et proposer. Un coup invalide est rejeté sans pénalité, et le client se resynchronise.

### 5.1 Échecs (Blitz et Bullet)

Les règles officielles de la FIDE s'appliquent, avec une validation serveur par la bibliothèque python-chess.

**Format** : duel 1v1. Cadences : 1+0, 2+1, 3+0, 3+2, 5+0 (minutes + secondes ajoutées par coup). Les couleurs sont tirées au sort ; en Revanche, elles sont inversées.

**Coups** : tous les coups légaux, y compris roque, prise en passant et promotion (choix de la pièce). Les « pré-coups » sont autorisés : le client envoie le coup à l'avance, et le serveur l'exécute s'il est légal à l'arrivée du tour.

**Chrono** : décompté côté serveur. Une compensation de latence d'au plus 300 ms par coup est appliquée. Si un joueur ne joue pas son premier coup en 20 s, la partie est annulée et les mises remboursées.

**Fins de partie :**

| Situation | Résultat |
| --- | --- |
| Échec et mat | Victoire |
| Abandon | Défaite de celui qui abandonne |
| Temps écoulé | Défaite, sauf si l'adversaire n'a pas le matériel pour mater : nulle |
| Pat | Nulle |
| Triple répétition de position | Nulle, déclarée automatiquement |
| 50 coups sans prise ni mouvement de pion | Nulle, déclarée automatiquement |
| Matériel insuffisant des deux côtés | Nulle |
| Nulle par accord | Autorisée seulement après le 30e coup en partie payante |

Nulle : mises remboursées sans commission. L'interdiction de nulle par accord avant le 30e coup empêche les nulles arrangées pour gonfler les statistiques.

**Déconnexion** : le chrono continue. Si le joueur ne revient pas sous 30 s, ou si son temps tombe avant, il perd.

### 5.2 Ludo

Le premier joueur qui amène tous ses pions au centre remporte le pot.

**Format** : 2 ou 4 joueurs, 4 pions chacun. Variante Ludo Rapide : 2 pions par joueur, pour des parties d'environ 5 min.

**Dé** : tiré par le serveur (1 à 6), puis animé côté client.

**Règles :**

- Un pion sort de la base uniquement sur un 6.
- Un 6 donne un lancer supplémentaire. Trois 6 de suite annulent le tour en cours.
- Le joueur choisit quel pion avancer. Si aucun coup n'est possible, le tour passe automatiquement.
- Capture : un pion qui termine son déplacement sur la case d'un pion adverse le renvoie à sa base. Le joueur qui capture rejoue une fois.
- Cases sûres : les 4 cases de départ et 4 cases marquées d'une étoile. Aucune capture n'y est possible, et plusieurs couleurs peuvent y cohabiter.
- Arrivée exacte : un pion entre au centre seulement avec le nombre exact. Faire entrer un pion donne un lancer supplémentaire.
- Blocs (option `blocks_enabled`, désactivée par défaut) : deux pions de même couleur sur une case forment un mur infranchissable.

**Chrono** : 10 s pour lancer et 10 s pour déplacer. À expiration, le serveur lance le dé et joue automatiquement : capture si possible, sinon sortie d'un pion, sinon le pion le plus avancé.

**Fin de partie** : à 2 joueurs comme à 4, la partie s'arrête au premier joueur qui a terminé ; il prend tout le pot net. En partie à 4, un joueur forfait voit ses pions retirés du plateau.

### 5.3 Domino (double-six)

Le premier joueur, ou la première équipe, qui pose toutes ses tuiles gagne. En cas de blocage, le plus petit total de points gagne.

**Matériel** : 28 tuiles, de 0-0 à 6-6.

**Format :**

- 1v1 : 7 tuiles chacun, les 14 restantes forment la pioche.
- 2v2 : 7 tuiles chacun, pas de pioche. Les partenaires sont assis face à face. En matchmaking, les équipes sont formées au hasard, sauf si deux amis s'inscrivent ensemble.

**Début** : le joueur qui a le double le plus fort commence en le posant. Si personne n'a de double, la tuile la plus lourde commence. En Revanche, le perdant de la manche précédente commence.

**Tour de jeu (15 s)** : poser une tuile dont une moitié correspond à l'une des deux extrémités de la chaîne. Sans tuile jouable : en 1v1, piocher jusqu'à pouvoir jouer (ou passer si la pioche est vide) ; en 2v2, passer. Au timeout, le serveur pose la tuile jouable la plus lourde, sinon pioche ou passe.

**Fin de manche :**

- **Domino** : un joueur pose sa dernière tuile ; lui (ou son équipe) gagne.
- **Blocage** : plus personne ne peut jouer. Chaque joueur additionne les points de ses tuiles. Le plus petit total gagne ; en 2v2, l'équipe de ce joueur gagne. À égalité parfaite, les mises sont remboursées sans commission.

**Gains en 2v2** : le pot net est partagé à parts égales entre les deux partenaires.

**Variante « Partie en 100 points »** (option) : plusieurs manches s'enchaînent. Le gagnant de chaque manche marque le total des points restants chez les adversaires. La première équipe ou le premier joueur à 100 points gagne le pot.

## 6. Règles des jeux de salle

### 6.1 Course Gravité (remplace « G Switch »)

C'est un jeu d'adresse : chaque joueur pilote son coureur. Le pari sur le coureur d'un autre n'existe pas, car ce serait un pari mutuel, soumis à d'autres règles juridiques.

**Format** : salon de 2 à 6 joueurs, manche de 20 à 60 s.

**Principe :**

- Tous les coureurs avancent automatiquement, à la même vitesse, sur une piste générée à partir d'une graine serveur. Tous les joueurs ont la même piste.
- Un tap inverse la gravité du coureur : il passe du sol au plafond, ou l'inverse.
- Un coureur qui heurte un obstacle ou sort de la piste est éliminé.
- Les coureurs sont des « fantômes » : ils ne se touchent pas. Chaque course est donc indépendante, ce qui rend la validation serveur fiable.
- La vitesse augmente de 5 % toutes les 10 s.

**Classement** : le premier qui franchit l'arrivée gagne. Si tous sont éliminés, la plus grande distance gagne. Deux joueurs arrivés ou éliminés au même tick partagent leur place.

**Répartition du pot net** : 2 à 3 joueurs, le 1er prend 100 % ; 4 à 6 joueurs, 1er 70 % et 2e 30 %.

**Anti-triche :**

1. La physique est déterministe : pas fixe de 60 ticks/s, calculs en entiers ou en virgule fixe.
2. Le client envoie uniquement ses taps, avec leur numéro de tick. Il n'envoie jamais sa position.
3. Le serveur rejoue la course de chaque joueur à partir de la graine et des taps. C'est ce résultat qui fait foi.
4. Un tap daté de plus de 200 ms dans le passé, ou dans le futur, est rejeté.
5. Le client affiche la course localement (prédiction) ; il reçoit les positions des autres à 10 Hz.

**Déconnexion** : le coureur continue sans tap jusqu'à son retour ou son élimination.

### 6.2 Loto 90

Le Loto se joue dans une salle à pot commun. Le pot net est réparti entre trois paliers : 1 ligne, 2 lignes, carton plein.

**Carton** : 3 lignes × 9 colonnes, 15 numéros (5 par ligne). La colonne 1 contient les numéros 1 à 9, la colonne 2 de 10 à 19, …, la colonne 9 de 80 à 90. Les cartons sont générés par le serveur.

**Achat** : le prix d'un carton est le palier de la salle (ex. 500 Ar). Un joueur achète de 1 à 6 cartons par partie. Le pot total est le prix d'un carton multiplié par le nombre de cartons vendus.

**Salles** : une partie est programmée toutes les 3 min (configurable) dans chaque salle. Les ventes ferment 10 s avant le tirage. Avec moins de 5 joueurs ou 10 cartons, la partie est annulée et remboursée intégralement.

**Tirage** : une boule toutes les 3 s (2 s en salle Rapide), sans remise, tirée par le serveur. Une partie dure environ 3 à 4 min.

**Répartition du pot net (configurable) :**

| Palier | Condition | Part |
| --- | --- | --- |
| 1 ligne | Une ligne complète sur un carton | 15 % |
| 2 lignes | Deux lignes complètes sur le même carton | 25 % |
| Carton plein | Les 15 numéros d'un carton | 60 % |

Les paliers se gagnent dans l'ordre. Plusieurs cartons gagnants sur la même boule se partagent la part du palier à égalité. Si un carton remplit deux paliers sur la même boule, il gagne les deux. La partie se termine au carton plein.

**Marquage** : automatique côté serveur. Le joueur n'a pas besoin d'annoncer sa victoire, et une déconnexion ne fait rien perdre. Le client marque visuellement les numéros.

## 7. Modèle économique et règles financières

Tous les montants sont en Ariary entiers (`BIGINT`), sans aucun nombre flottant. La commission est exprimée en points de base (`commission_bps`, 100 bps = 1 %). Chaque partie respecte l'invariant : **somme des gains versés + commission = pot total**.

**Paliers de mise** (configurables par l'admin) : 500, 1 000, 2 000, 5 000, 10 000, 25 000 Ar.

**Calcul des gains :**

$$
\begin{aligned}
\text{pot\_total} &= \textstyle\sum \text{mises} \\
\text{commission} &= \left\lfloor \text{pot\_total} \times \text{commission\_bps} / 10\,000 \right\rfloor \\
\text{pot\_net} &= \text{pot\_total} - \text{commission} \\
\text{gain}_i &= \left\lfloor \text{pot\_net} \times \text{part}_i / 100 \right\rfloor
\end{aligned}
$$

**Arrondis** : la commission est arrondie à l'Ariary inférieur. Quand un gain est partagé entre plusieurs gagnants, chacun reçoit la part arrondie à l'inférieur. Le reste (quelques Ariary au plus) va au gagnant au plus petit numéro de siège, pour que l'invariant tienne toujours.

**Ticket de confirmation** (exemple : duel Tsabo Sivy à 1 000 Ar, commission 800 bps) :

| Ligne | Montant |
| --- | --- |
| Votre mise | 1 000 Ar |
| Pot total (2 joueurs) | 2 000 Ar |
| Commission plateforme (8 %) | 160 Ar |
| Gain net si vous gagnez | 1 840 Ar |
| Bénéfice si vous gagnez | + 840 Ar |

**Cycle financier d'une partie :**

1. **Verrouillage** : `available_balance` − mise, `locked_balance` + mise, écriture `STAKE_LOCK`.
2. **Annulation ou égalité remboursée** : `locked_balance` − mise, `available_balance` + mise, écriture `STAKE_REFUND`. Aucune commission.
3. **Règlement** : une seule transaction PostgreSQL. Les wallets des joueurs sont verrouillés (`SELECT … FOR UPDATE`) par ordre croissant de `user_id`, pour éviter les blocages mutuels. Chaque joueur voit sa mise retirée de `locked_balance` (`STAKE_SETTLE`). Les gagnants reçoivent `WIN_PAYOUT`. La commission est créditée au compte système PLATFORM (`COMMISSION`). Le match passe à `FINISHED`. La clé d'idempotence `match:{id}:settle` interdit un double règlement.

**Dépôts et retraits (couche PaymentProvider) :**

- Interface commune à tous les opérateurs : `initiate_deposit`, `initiate_payout`, `verify_callback` (vérification de signature), `fetch_status`.
- Statuts : `PENDING`, `CONFIRMED`, `FAILED`, `REJECTED`, `EXPIRED`. Chaque demande porte une clé d'idempotence unique.
- **Dépôt** : crédité seulement à `CONFIRMED`, par un callback vérifié ou par le job de réconciliation qui interroge l'opérateur toutes les 5 min. Minimum : 500 Ar.
- **Retrait** : à la demande, le montant passe en réserve (`WITHDRAWAL_HOLD`). En dessous du seuil configurable, le retrait est automatique ; au-dessus, un admin le valide. Succès : `WITHDRAWAL`. Échec ou rejet : `WITHDRAWAL_RELEASE`, le montant revient au solde. Minimum : 1 000 Ar.
- Les frais opérateur sont affichés avant confirmation.

**Bonus (solde séparé `bonus_balance`) :**

- Le bonus n'est ni misable ni retirable directement. Il se convertit en solde réel par tranches : chaque 1 000 Ar misés en parties payantes décidées convertit 100 Ar de bonus (ratio configurable). Un bonus non converti expire après 30 jours.
- Le bonus d'inscription exige le niveau KYC N1.
- **Parrainage** : le parrain reçoit son bonus quand le filleul atteint N1 et 10 000 Ar de mises cumulées. Il est refusé si les deux comptes partagent l'appareil, l'IP ou le numéro Mobile Money.
- **Missions quotidiennes** : récompensées en bonus. Seules les parties payantes décidées comptent (pas les nulles ni l'Entraînement).

**Ligues hebdomadaires** (par jeu et globale) : les points dépendent des victoires payantes, pondérées par la mise. Au plus 10 parties contre un même adversaire comptent par semaine.

**Réconciliation quotidienne** : la somme de tous les soldes (disponible, verrouillé, bonus, réserves de retrait) doit égaler la somme du grand livre. Tout écart déclenche une alerte admin et bloque les retraits automatiques.

## 8. Architecture technique

Le backend est un FastAPI 100 % asynchrone. Chaque match actif a un seul worker propriétaire. PostgreSQL détient la vérité financière ; Redis détient l'état temps réel.

**Frontend :**

- SPA React + TypeScript (Vite). Next.js n'est pas retenu : le rendu serveur n'apporte rien à une application de jeu connectée.
- Poker, Rami, Tsabo Sivy, Domino et Loto en DOM/SVG + CSS. Ludo et Course Gravité en Canvas (PixiJS ou Canvas 2D).
- Chaque jeu est chargé à la demande (lazy-load). Le bundle initial doit faire moins de 200 Ko compressé.
- Application installable (PWA), sons et images mis en cache.

**Backend :**

- Python 3.12+, FastAPI, Uvicorn. Aucun appel bloquant dans une route `async def`. Les calculs lourds (rejeu de la Course Gravité) passent par `asyncio.to_thread` ou un worker dédié.
- API REST : authentification, profil, wallet, paiements, historique, règles, admin.
- WebSocket : matchmaking, jeux, chats.
- Bibliothèques : python-chess pour les échecs (licence GPL-3, acceptable tant que le code serveur n'est pas distribué) et treys (MIT) pour l'évaluation des mains de poker.

**Authentification** : un JWT d'accès de 15 min et un refresh token de 30 jours (révocable, stocké en base). Le WebSocket ne reçoit jamais le JWT dans l'URL : le client obtient d'abord un ticket à usage unique valable 30 s, via l'API REST.

**Moteur de jeu :**

- Classe `BaseGameEngine` avec : `create_state`, `apply_action`, `on_timeout`, `on_disconnect`, `is_finished`, `compute_results`, `public_view(player)`. Les moteurs sont des fonctions pures, testables sans réseau.
- **Propriété d'un match** : au démarrage, un worker prend un verrou Redis `match:{id}:owner` (avec durée de vie, renouvelé). Toutes les actions de ce match lui sont transmises via Redis. Si le worker meurt, un autre reprend le verrou et recharge l'état.
- **Timers** : stockés dans un sorted set Redis (échéance → match). Une boucle unique, protégée par un verrou, déclenche les timeouts. Ils survivent ainsi à un redémarrage.
- **Numéro de séquence** : chaque événement de jeu en porte un. Les événements sont stockés dans un Redis Stream par match. À la reconnexion, le client envoie son dernier numéro et reçoit ce qu'il a manqué, ou l'état complet.
- **Snapshot** : l'état est sauvegardé dans `matches.state_snapshot_json` à chaque fin de tour.
- **Reprise après crash** : au démarrage et toutes les minutes, un job cherche les matchs `ACTIVE` sans propriétaire depuis plus de 60 s. Il les reprend depuis le snapshot, ou les annule et rembourse.

**Chats** : Redis Pub/Sub pour la diffusion (une perte ponctuelle est acceptable pour un chat). Messages enregistrés dans PostgreSQL. Les 50 derniers messages par canal sont gardés en cache Redis.

**Aléatoire** : `secrets.SystemRandom()` pour tous les tirages. Engagement : `sha256(graine)` est publié au démarrage du match, et la graine est révélée à la fin.

**Infrastructure (Docker Compose) :**

| Service | Rôle | Exposition |
| --- | --- | --- |
| nginx | Reverse proxy, HTTPS, upgrade WebSocket (timeout 3 600 s), fichiers statiques du frontend | 80 et 443 publics |
| api | FastAPI, plusieurs workers Uvicorn | Réseau interne app_net |
| worker | Timers, réconciliation, paiements, reprise après crash | app_net |
| postgres | PostgreSQL 17, volume nommé, healthcheck, sauvegarde quotidienne chiffrée hors serveur | app_net uniquement |
| redis | Redis 7, AOF activé, mot de passe, healthcheck | app_net uniquement |

Tous les secrets passent par `.env` (non versionné). Le fichier `.env.example` liste les variables sans valeur réelle.

**Hébergement** : à choisir pour minimiser la latence depuis Madagascar (à mesurer : Maurice, Réunion, Afrique du Sud, Europe). Objectif : moins de 150 ms aller-retour depuis Antananarivo en 4G.

**Observabilité** : logs JSON structurés, métriques Prometheus (latence WebSocket, matchs actifs, erreurs de règlement, écarts de réconciliation), alertes vers l'admin.

## 9. Modèle de données (PostgreSQL)

Le grand livre est séparé des demandes de paiement : `payment_requests` change de statut, `ledger_entries` n'est jamais modifié ni supprimé. Les montants sont en `BIGINT` ; les identifiants en UUID ou `BIGINT` ; les dates en `TIMESTAMPTZ`.

**Comptes et finances :**

| Table | Colonnes principales | Contraintes et remarques |
| --- | --- | --- |
| users | id, username, phone, email, password_hash, role (player, admin, support, system), date_of_birth, kyc_level (N0 à N2), phone_verified, is_banned, muted_until, self_excluded_until, created_at, last_login_at | phone unique ; un utilisateur system nommé PLATFORM reçoit les commissions |
| wallets | user_id, available_balance, locked_balance, bonus_balance, withdrawal_hold, currency (MGA), version, updated_at | CHECK ≥ 0 sur les 4 soldes |
| ledger_entries | id, user_id, type, amount (signé), balance_after, match_id, payment_request_id, idempotency_key, created_at, metadata_json | idempotency_key unique ; insertion seule (droits SQL révoqués pour UPDATE et DELETE) |
| payment_requests | id, user_id, direction (DEPOSIT, WITHDRAWAL), provider, amount, fee, msisdn, status, provider_ref, idempotency_key, reviewed_by, created_at, updated_at | idempotency_key unique ; provider_ref unique par opérateur |
| kyc_documents | id, user_id, type, file_ref (chiffré), status, reviewed_by, created_at | |
| responsible_limits | user_id, deposit_daily, deposit_weekly, deposit_monthly, pending_increase_at | |

**Types d'écritures (`ledger_entries.type`)** : `DEPOSIT`, `WITHDRAWAL_HOLD`, `WITHDRAWAL`, `WITHDRAWAL_RELEASE`, `STAKE_LOCK`, `STAKE_REFUND`, `STAKE_SETTLE`, `WIN_PAYOUT`, `COMMISSION`, `BONUS_GRANT`, `BONUS_CONVERSION`, `BONUS_EXPIRY`, `ADJUSTMENT` (correction admin, motif obligatoire).

**Jeux et matchs :**

| Table | Colonnes principales | Contraintes et remarques |
| --- | --- | --- |
| game_configs | game_code, version, display_name, stake_tiers (tableau), min_players, max_players, commission_bps, turn_timeout_sec, reconnect_grace_sec, payout_shares_json, rules_json, is_active | clé (game_code, version) ; une modification crée une nouvelle version |
| matches | id, game_code, config_version, mode (PAID, PRACTICE), status (WAITING, ACTIVE, FINISHED, CANCELLED), stake_amount, total_pot, commission_bps, commission_amount, seed_hash, seed, state_snapshot_json, last_seq, owner_worker, rematch_of, started_at, ended_at, cancel_reason | |
| match_players | match_id, user_id, seat_number, team, stake_amount, result (WIN, LOSS, DRAW, FORFEIT, REFUNDED), rank, payout_amount, is_bot | clé (match_id, seat_number) |
| match_events | match_id, seq, actor_id, action_json, created_at | historique complet, pour l'audit et les litiges |
| loto_cards | id, match_id, user_id, numbers (tableau de 15) | |

**Social et fidélisation :**

| Table | Colonnes principales |
| --- | --- |
| chat_messages | id, channel (global, game:&lt;code&gt;, match:&lt;id&gt;), user_id, content, is_deleted, created_at |
| chat_reports | id, message_id, reporter_id, reason, status |
| sanctions | id, user_id, type (MUTE, BAN, WITHDRAWAL_BLOCK), until, reason, admin_id |
| referrals | referrer_id, referee_id, status, rewarded_at |
| missions et user_missions | définition, progression, récompense |
| league_scores | season, game_code, user_id, points |
| devices | user_id, fingerprint, ip, first_seen, last_seen |
| admin_audit_log | id, admin_id, action, target, before_json, after_json, created_at |
| refresh_tokens | id, user_id, token_hash, expires_at, revoked_at |

## 10. Sécurité, anti-triche et anti-collusion

Le serveur ne fait jamais confiance au client. Toute opération financière est atomique, idempotente et tracée.

**Finances :**

- `SELECT … FOR UPDATE` sur chaque wallet modifié, dans l'ordre croissant de `user_id`.
- Clé d'idempotence sur chaque écriture et chaque appel de paiement.
- Callbacks opérateur vérifiés par signature et liste d'IP autorisées.
- Tests de concurrence obligatoires : 100 demandes simultanées sur un même wallet ne doivent jamais produire de solde négatif ni de double crédit.

**Comptes :**

- Mots de passe hachés avec Argon2id. Connexion limitée à 5 essais par 15 min.
- OTP SMS pour l'inscription, le changement de numéro et chaque retrait.
- Un seul compte par numéro de téléphone et par numéro Mobile Money. Empreinte d'appareil et IP enregistrées.

**Collusion et transferts déguisés :**

- Pas de mini-chat texte au Poker.
- Interdiction de rejoindre une table payante où se trouve déjà un compte partageant l'appareil ou l'IP (sauf Loto).
- Détection automatique, avec revue admin :
  - paires de joueurs qui s'affrontent très souvent ;
  - abandons ou timeouts répétés au profit du même adversaire (chip dumping) ;
  - nulles fréquentes entre mêmes joueurs ;
  - taux de victoire anormal sur un volume important.
- Les retraits d'un compte sous enquête sont suspendus (`WITHDRAWAL_BLOCK`).

**Triche par logiciel :**

- Échecs : comparaison des coups joués avec ceux d'un moteur, en tâche de fond, sur les parties à forte mise et les joueurs signalés.
- Course Gravité : rejeu serveur (section 6.1). Un rythme de taps impossible pour un humain est signalé.
- Aucune information cachée (cartes, pioche, graine) n'est envoyée au client avant le moment où elle doit être visible.

**Chats :**

- 1 message par 1,5 s par utilisateur, limité via Redis. Longueur maximale : 300 caractères.
- Liens bloqués, sauf domaines autorisés. Filtre de mots interdits. Numéros de téléphone masqués, pour empêcher les arnaques hors plateforme.
- Signalement par les joueurs ; mute et ban par les admins et modérateurs.
- Le Chat Global est réservé aux comptes N1 ou plus, pour limiter le spam.

**Administration** : accès admin protégé par double authentification. Chaque action admin est inscrite dans `admin_audit_log`. Un ajustement de solde au-delà d'un seuil exige la validation d'un second admin.

## 11. Roadmap de développement

Le projet se construit en 10 étapes. Chacune livre un résultat testable et a un critère de sortie. Le frontend avance dès l'étape 4 ; l'argent réel n'arrive qu'à l'étape 7.

1. **Socle** : arborescence, docker-compose.yml, Dockerfiles, nginx.conf, .env.example, CI (lint, typage, tests).
   - Sortie : `docker compose up` démarre tous les services avec leurs healthchecks au vert.
2. **Finances** : modèles SQLAlchemy async, migrations Alembic, service Wallet et grand livre, compte PLATFORM, job de réconciliation.
   - Sortie : tests de concurrence sur le wallet réussis ; invariant du pot vérifié par tests de propriétés.
3. **Comptes et temps réel** : inscription avec OTP, JWT et refresh token, ticket WebSocket, gestionnaire de connexions, Chat Global et chats par jeu (Pub/Sub, limitation de débit, modération).
   - Sortie : deux workers diffusent les mêmes messages ; un spammeur est bloqué.
4. **Moteur générique et Tsabo Sivy** : BaseGameEngine, propriété des matchs, timers Redis, numéros de séquence, reprise après crash, matchmaking, Revanche, mode Entraînement. Frontend minimal : lobby, ticket, table Tsabo Sivy.
   - Sortie : une partie complète avec mise de test sur mobile ; tuer un worker en cours de partie ne bloque aucun fonds.
5. **Admin** : gestion des joueurs, KYC, sanctions, configuration des jeux et paliers, validation des retraits, journal d'audit, tableau de bord des alertes.
   - Sortie : un admin peut créditer un dépôt manuel et valider un retrait de test.
6. **Domino et Échecs** : deux moteurs déterministes, pour valider la généricité du moteur. Interfaces correspondantes.
   - Sortie : couverture de tests des règles ≥ 90 % ; parties de bout en bout sur mobile.
7. **Paiements réels** : intégration du premier opérateur Mobile Money, KYC N1/N2, limites de jeu responsable. Lancement bêta fermée, sous réserve de l'autorisation légale.
   - Sortie : dépôts et retraits réels réconciliés sur 7 jours sans écart.
8. **Loto 90 et Ludo** : salles programmées, Canvas pour Ludo.
9. **Rami, puis Poker Sit & Go** : les deux moteurs les plus complexes ; détection de collusion activée avant l'ouverture du Poker.
10. **Course Gravité, bonus, missions, parrainage, ligues** : les fonctions de fidélisation arrivent quand l'anti-abus est en place.

**Tests exigés à chaque étape** : tests unitaires des moteurs (fonctions pures), tests de propriétés sur l'invariant financier, tests de concurrence sur le wallet, tests de bout en bout WebSocket, test de charge avant chaque ouverture publique (objectif : 2 000 connexions simultanées par nœud).

## 12. Décisions ouvertes à valider

Ces points ont une valeur par défaut dans ce document, mais doivent être confirmés par le porteur du projet ou un juriste.

- [x] Autorisation légale : quel régime et quelle autorité pour une plateforme de jeux d'argent en ligne à Madagascar, et quel délai d'obtention ?
- [x] Tsabo Sivy : les mains spéciales (brelan, trois figures) et l'échange d'une carte correspondent-ils à la pratique locale ?
- [x] Taux de commission par jeu (défaut proposé : 800 bps pour les duels, 1 000 bps pour le Loto et le Poker).
- [x] Nulles aux Échecs et en Tsabo Sivy : remboursement sans commission (défaut) ou commission prélevée ?
- [x] Premier opérateur Mobile Money à intégrer (MVola, Orange Money ou Airtel Money) et conditions du contrat marchand.
- [x] Plafonds KYC : montant de retrait autorisé en N1 avant d'exiger N2.
- [x] Seuil de validation manuelle des retraits et délai de traitement promis.
- [x] Montant du bonus d'inscription et ratio de conversion.
- [x] Hébergement : région retenue après mesure de latence depuis Antananarivo.
- [x] Durée légale de conservation des données financières et KYC.
