# PvP Ariary

Plateforme de jeux Player vs Player avec mises en Ariary (MGA).
Spécification : [Cahier des charges v2](docs/cahier-des-charges-v2.md).

## Démarrage rapide

Prérequis : Docker + Docker Compose v2.24 ou plus, `make`, `openssl`.

```bash
make env     # crée .env avec des secrets aléatoires
make up      # build + démarrage, attend que tous les services soient healthy
```

- Application : http://localhost:8088
- Documentation de l'API (dev uniquement) : http://localhost:8088/api/docs
- PostgreSQL (dev, pour pgAdmin/psql) : `127.0.0.1:55432`

`make help` liste toutes les commandes (tests, lint, typage, logs…).

## Architecture

```
                 :8088 (dev) / :80 + :443 (prod)
                              │
                         ┌────▼────┐   réseau edge
                         │  nginx  │   SPA React + reverse proxy
                         └────┬────┘
              /api/*  /ws/*   │
┌─────────────────────────────▼───────────────────────── app_net (interne, sans Internet)
│   ┌───────┐      ┌────────┐      ┌──────────┐      ┌───────┐
│   │  api  │      │ worker │      │ postgres │      │ redis │
│   └───┬───┘      └───┬────┘      └──────────┘      └───────┘
└───────┼──────────────┼──────────────────────────────────────
        └──────┬───────┘   réseau egress (sortie Internet : Mobile Money, SMS)
```

| Service | Rôle |
| --- | --- |
| nginx | HTTPS (prod), upgrade WebSocket, fichiers statiques du frontend, limitation de débit par IP |
| api | FastAPI asynchrone : REST sous `/api`, WebSocket sous `/ws` |
| migrate | Tâche ponctuelle : applique les migrations Alembic, puis s'arrête ; api et worker attendent sa réussite |
| worker | Tâches de fond : réconciliation quotidienne ; plus tard timers de jeu, reprise après crash, paiements |
| postgres | PostgreSQL 17 : vérité financière |
| redis | Redis 7 (AOF) : temps réel, matchmaking, Pub/Sub |

PostgreSQL et Redis ne sont jamais exposés publiquement et n'ont pas d'accès Internet.
En dev, PostgreSQL est publié uniquement sur `127.0.0.1`.

## Arborescence

```
backend/            API FastAPI + worker (Python 3.13, uv)
  app/api/          routes REST
  app/core/         configuration, logs, Redis
  app/db/           moteur SQLAlchemy async, base déclarative
  app/models/       modèles : users, wallets, ledger_entries, payment_requests, matches…
  migrations/       migrations Alembic
  app/worker.py     processus de fond
  tests/
frontend/           SPA React + TypeScript (Vite)
infra/nginx/        image nginx, configurations HTTP (dev) et HTTPS (prod)
docker-compose.yml           stack de base
docker-compose.override.yml  surcharges dev (rechargement à chaud, port PostgreSQL local)
docker-compose.prod.yml      surcharge production (HTTPS)
```

## Base de données

- `make migrate` : applique les migrations sur la base de dev (fait aussi automatiquement par `make up`).
- `make migration m="ajout table x"` : génère une migration à partir des modifications des modèles. Relire le fichier généré avant de le commiter.
- Le grand livre (`ledger_entries`) n'accepte que des insertions : un trigger refuse `UPDATE`, `DELETE` et `TRUNCATE`.
  Chaque écriture porte un `account` (AVAILABLE, LOCKED, BONUS, WITHDRAWAL_HOLD) : un mouvement entre deux soldes
  (ex. `STAKE_LOCK`) produit deux lignes, ce qui permet de réconcilier chaque solde de chaque wallet avec le grand livre.
- Le compte système `PLATFORM`, qui reçoit les commissions, est créé par la migration initiale.
- Réconciliation : chaque jour à `RECONCILIATION_HOUR_UTC` (défaut 0, soit 03:00 à Madagascar), le worker vérifie
  que chaque solde de chaque wallet égale la somme de ses lignes au grand livre. Un écart est journalisé en CRITICAL
  et bloque les retraits automatiques jusqu'à la prochaine vérification sans écart. `make reconcile` la lance à la main.

## Comptes et authentification

| Route | Rôle |
| --- | --- |
| `POST /api/auth/otp` | Envoie un code SMS à 6 chiffres (5 min, 5 essais, 1 envoi par minute et par numéro) |
| `POST /api/auth/register` | Crée le compte (niveau KYC N0) : code OTP, pseudo, mot de passe, date de naissance (18 ans ou plus), consentement |
| `POST /api/auth/login` | Numéro ou pseudo + mot de passe ; 5 essais par 15 min et par compte |
| `POST /api/auth/refresh` | Échange le refresh token contre une nouvelle paire ; rejouer un ancien token coupe toutes les sessions |
| `POST /api/auth/logout` | Révoque le refresh token |
| `GET /api/me` | Profil de l'utilisateur connecté (`Authorization: Bearer <access_token>`) |

Les erreurs renvoient un code stable dans `detail` (`invalid_code`, `underage`, `too_many_attempts`…), traduit par le frontend.
En dev (`SMS_PROVIDER=console`), le SMS est écrit dans les logs de l'api : `docker compose logs api | grep "votre code"`.
Ce mode est refusé en production : il faudra brancher un vrai fournisseur SMS avant le lancement.

## Temps réel (WebSocket)

1. `POST /api/ws/ticket` (authentifié) renvoie un ticket à usage unique, valable 30 s.
2. Le client ouvre `wss://…/ws/connect?ticket=<ticket>`. Le JWT ne passe jamais dans une URL.
3. Messages client : `{"type":"ping"}`, `{"type":"subscribe","channel":"chat:global"}`, `{"type":"unsubscribe",…}`,
   `{"type":"chat","channel":"chat:global","content":"Salama"}`.
   Messages serveur : `hello`, `pong`, `subscribed`, `chat_ack` (`id`), `event` (`channel` + `data`), `error` (`code`).

Chaque worker de l'API garde ses propres connexions ; un message publié passe par Redis Pub/Sub et chaque worker
le remet à ses abonnés locaux. Chaque connexion a sa propre file d'envoi : un client trop lent est déconnecté
(code 4008) sans ralentir les autres. Codes de fermeture : 4401 ticket invalide, 4403 compte banni.

### Chats

Canaux : `chat:global` et `chat:game:<code>` (`tsabo_sivy`, `poker`, `rami`, `echecs`, `ludo`, `domino`,
`course_gravite`, `loto`). Tout compte peut lire ; écrire dans le Chat Global demande le niveau KYC N1.

- 1 message par 1,5 s et par utilisateur (Redis, partagé par tous les workers), 300 caractères au plus ;
- liens refusés, sauf vers `CHAT_ALLOWED_DOMAINS` ; numéros de téléphone masqués ;
  mots interdits remplacés par des `*` (liste de base + `CHAT_BANNED_WORDS`, sans tenir compte des majuscules,
  accents, lettres répétées ni chiffres à la place des lettres) ;
- un compte muet (`muted_until`) ou banni ne peut pas écrire.

Codes d'erreur : `rate_limited` (+ `retry_after_ms`), `muted` (+ `until`), `kyc_required`, `message_too_long`,
`empty_message`, `link_not_allowed`, `forbidden_channel`, `account_banned`.

Les messages sont enregistrés dans `chat_messages` ; les 50 derniers de chaque canal sont gardés dans Redis.
`GET /api/chat/history?channel=chat:global` les renvoie, du plus ancien au plus récent ; si Redis a perdu la liste,
elle est reconstruite depuis PostgreSQL.

### Modération

Les modérateurs sont les comptes de rôle `admin` ou `support`. Les autres comptes reçoivent `403 staff_only`.

| Route | Qui | Effet |
| --- | --- | --- |
| `POST /api/chat/messages/{id}/report` `{"reason"}` | tout joueur | signale un message (une fois par joueur, 20 par heure) |
| `GET /api/moderation/reports?status=OPEN` | modérateur | file des signalements, avec le message et son auteur |
| `POST /api/moderation/reports/{id}/dismiss` | modérateur | classe le signalement sans suite |
| `DELETE /api/moderation/messages/{id}` | modérateur | masque le message (gardé en base comme preuve), le retire de l'historique et des chats ouverts (`chat_deleted`) |
| `POST /api/moderation/users/{id}/mute` `{"minutes","reason"}` | modérateur | interdit d'écrire, 30 jours au plus ; le joueur est prévenu (`muted`) |
| `POST /api/moderation/users/{id}/unmute` | modérateur | lève le mute |
| `POST /api/moderation/users/{id}/ban` `{"reason"}` | modérateur | bloque le compte, révoque ses sessions, ferme ses WebSockets sur tous les workers (code 4403) |
| `POST /api/moderation/users/{id}/unban` | modérateur | lève le ban |

Chaque sanction est inscrite dans `sanctions`, avec son auteur, son motif et sa levée. Supprimer un message, ou sanctionner son
auteur, clôt ses signalements ouverts. Les comptes staff ne peuvent pas être sanctionnés par ces routes.

## Production

1. `cp .env.example .env`, mettre `ENV=production` et des secrets forts.
   L'API refuse de démarrer si un secret contient encore `change-me`.
2. Placer les certificats TLS dans `infra/certs/` (`fullchain.pem`, `privkey.pem`).
3. `make prod-up`

## Qualité

- `make lint` : ruff (règles `ASYNC` : aucun appel bloquant dans une fonction `async def`)
- `make typecheck` : mypy strict et tsc
- `make test` : pytest. Les tests PostgreSQL utilisent la base `<POSTGRES_DB>_test`, recréée à chaque lancement ; ils demandent `make up` (sinon ils sont ignorés, sauf en CI où ils sont obligatoires)
- La CI GitHub Actions lance ces trois commandes, puis démarre toute la stack et vérifie les healthchecks.
