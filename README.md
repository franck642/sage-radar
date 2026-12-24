# Sage Opportunity Radar (version légère gratuite)

Veille automatique d'opportunités Sage 100 / Sage X3, exécutée par GitHub Actions.

## Avancement
- [x] Phase 1 : structure, configuration, base SQLite, tests
- [x] Phase 2 : collecte (alertes Gmail, France Travail, Adzuna, RSS, recherche web). Sites africains : Phase 2b
- [x] Phase 3 : normalisation, vérification des liens et dates, pré-score
- [x] Phase 4 : analyse IA (Gemini) : résumé, score, compétences à mettre en avant
- [x] Phase 5 : cycle automatique toutes les 48 h (GitHub Actions), relances, santé
- [x] Phase 6 : notifications Telegram, e-mail et centre de notifications (en base)
- [x] Phase 7 : tableau de bord local (indicateurs, graphiques, filtres, fiches, suivi, profil)
- [ ] Phases 8 à 10 : tests, mise en ligne, vérification autonome

## Installation locale (Windows, macOS ou Linux)
Prérequis : Python 3.10 ou plus récent.

```bash
cd sage-radar
python -m venv .venv
# Windows : .venv\Scripts\activate      macOS/Linux : source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env        # Windows : copy .env.example .env
python -m radar check-config
python -m radar init-db
python -m radar stats
python -m pytest -q
```

## Fichiers à personnaliser
- `config/profile.yaml` : votre profil, compétences (poids 1-10) et mots-clés de recherche.
- `config/settings.yaml` : fréquence (48 h), heure d'envoi, fuseau Africa/Abidjan, seuils.
- `config/sources.yaml` : sources de collecte. Passez `enabled: true` quand la clé correspondante est prête.
- `.env` : secrets en local. Sur GitHub : Settings > Secrets and variables > Actions.

## Sécurité
- Le dépôt GitHub doit être **privé** (il contiendra votre profil et la base de données).
- Ne versionnez jamais `.env`.

## Persistance des données sur GitHub Actions
Un job GitHub Actions repart d'un environnement vide. En Phase 5, chaque cycle récupère
`data/radar.db` dans le dépôt privé, la met à jour, puis la renvoie par commit.

## Lancer une collecte (Phase 2)
```bash
python -m radar collect                      # toutes les sources activées
python -m radar collect --source adzuna      # une seule source (même désactivée), pratique pour tester
```
Activez une source en passant `enabled: true` dans `config/sources.yaml` après avoir renseigné ses secrets dans `.env`.

## Traiter et consulter les annonces (Phase 3)
```bash
python -m radar collect          # récupère les annonces
python -m radar process          # normalise, vérifie liens/dates, calcule le pré-score
python -m radar list             # classement : freelance > CDI > CDD > autres, puis score
python -m radar list --min-score 40 --limit 20
python -m radar list --all       # inclut les annonces expirées
```
Statuts : **ACTIVE** (lien vérifié), **non vérifiée** (site qui refuse les robots, ex. LinkedIn),
**injoignable**, **EXPIRÉE**. Une annonce n'est jamais « active » sans vérification réelle.

Réglages facultatifs dans `config/settings.yaml`, section `verification` :
`recheck_days` (4), `max_checks_per_run` (100), `request_delay_seconds` (1).

## Analyse IA (Phase 4)
```bash
python -m radar analyze            # analyse les meilleures annonces non encore analysées
python -m radar analyze --limit 5  # test avec 5 annonces seulement
python -m radar show 12            # fiche détaillée de l'annonce n°12
```
- Modèle et quota réglables dans `config/settings.yaml`, section `ai` (`model`, `fallback_models`, `max_per_run`).
- Les annonces expirées ou au pré-score trop faible ne sont pas envoyées à l'IA (économie de quota).
- Score final = 70 % IA + 30 % pré-score. Une annonce déjà analysée n'est jamais ré-analysée.
- Seules vos compétences sont envoyées à l'IA, jamais votre nom ni vos coordonnées.
- Palier gratuit Google : les données envoyées peuvent servir à améliorer leurs produits.

## Cycle automatique (Phase 5)
```bash
python -m radar run-cycle           # lance un cycle seulement s'il est dû (48 h écoulées)
python -m radar run-cycle --force   # lance un cycle tout de suite
python -m radar health              # état du planificateur (code de sortie 1 si anormal)
python -m radar schedule-info       # ligne cron correspondant à l'heure d'envoi
```
Un cycle = collecte -> traitement (liens, dates, pré-score) -> analyse IA. En cas d'échec complet,
il est relancé automatiquement (`max_retries`, `retry_delay_minutes` dans settings.yaml). Une panne de
l'IA ne fait pas échouer le cycle : il est marqué « partiel ». Un cycle resté bloqué plus de 3 h est clôturé.

### Mise en ligne sur GitHub (gratuit)
1. Créez un dépôt **privé** sur github.com (par exemple `sage-radar`).
2. Dans le dossier du projet : `git init`, `git add .`, `git commit -m "Sage Radar"`, puis les commandes
   « push an existing repository » affichées par GitHub. Vérifiez que `.env` n'est PAS dans la liste (`git status`).
3. Sur GitHub : Settings > Secrets and variables > Actions > New repository secret. Créez un secret par
   variable du fichier `.env` qui est remplie (GEMINI_API_KEY, GMAIL_ADDRESS, GMAIL_APP_PASSWORD,
   ADZUNA_APP_ID, ADZUNA_APP_KEY...).
4. Onglet Actions > « Radar (cycle toutes les 48 h) » > Run workflow : premier cycle manuel.
5. Ensuite le cycle se déclenche seul chaque jour à 08:00 (Abidjan) et ne s'exécute réellement que toutes les 48 h.
La base `data/radar.db` est sauvegardée dans le dépôt après chaque cycle. Faites `git pull` avant de relancer
le radar en local, pour ne pas créer de conflit.

## Si l'IA est indisponible
- `python -m radar ai-models` liste les modèles Gemini réellement disponibles pour votre clé (a copier dans `settings.yaml`, section `ai`).
- Un modèle surchargé (HTTP 503) est abandonné au profit du suivant (`fallback_models`). Si aucun ne répond, l'analyse s'arrête,
  le cycle est marqué « partiel » et l'analyse est rattrapée automatiquement au prochain passage quotidien, sans attendre 48 h.

## Notifications (Phase 6)
```bash
python -m radar notify-test    # message de test sur Telegram et par e-mail
python -m radar report         # aperçu du rapport, sans rien envoyer
```
- À la fin de chaque cycle : rapport Telegram + e-mail, **même sans nouveauté** (confirmation que la recherche a eu lieu).
  Un cycle en échec est signalé aussi. Freelance toujours en premier, puis CDI, CDD, autres.
- Seules les annonces non expirées et au score >= `min_score_notify` (60) sont listées, et chacune n'est notifiée qu'une fois.
- Un rapport dont tous les canaux ont échoué est renvoyé automatiquement au passage quotidien suivant.
- E-mail : envoyé depuis le Gmail dédié vers `NOTIFY_EMAIL_TO` (plusieurs adresses séparées par des virgules),
  ou vers le Gmail dédié lui-même si cette variable est vide. Pour GitHub, créez aussi un secret `NOTIFY_EMAIL_TO` si vous l'utilisez
  et un secret pour chaque variable Telegram : `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`.
- Les secrets sont retirés de tous les messages d'erreur avant d'être enregistrés dans la base.

## Tableau de bord (Phase 7)
```bash
git pull                      # récupère la base mise à jour par le cycle GitHub
python -m radar dashboard     # ouvre http://localhost:8501 (Ctrl+C pour arrêter)
python -m radar dashboard --port 8600 --no-browser
```
Aucune installation supplémentaire. Écrans : tableau de bord (indicateurs cliquables, 5 graphiques), opportunités (cartes en grille ou liste, panneau « Faire une recherche », pagination de 15,
recherche globale, tri freelance d'abord), fiche détaillée (résumé IA, statut de candidature, favoris, notes), notifications,
historique des cycles, « Mon profil professionnel » (modifie `config/profile.yaml`, copie de sécurité `.bak`).
- Le serveur n'écoute que sur votre ordinateur (127.0.0.1). La base du radar est ouverte en lecture seule.
- Vos statuts, favoris et notes sont dans `data/tracking.db`, **hors dépôt** : ils ne créent donc jamais de conflit avec le cycle
  automatique. Copiez ce fichier de temps en temps pour le sauvegarder.
- Après une modification du profil : `git add config/profile.yaml`, `git commit`, `git push`.

## Orientation Côte d'Ivoire et Afrique
- **Score** : Côte d'Ivoire +25, Afrique de l'Ouest +18, autres pays d'Afrique +14, à distance +12, sur site hors d'Afrique -12.
  Réglable dans `config/settings.yaml` : `scoring: {location_points: {zone1: 25, zone2: 18, zone3: 14, remote: 12, onsite: -12}}`.
- **IA** : priorité géographique explicite (Côte d'Ivoire, puis Afrique de l'Ouest, puis reste de l'Afrique, puis télétravail).
- **Recherche web (Serper, gratuit)** : d'abord des requêtes ciblées sur emploi.ci, goafricaonline.com, michaelpageafrica.com, puis vos mots-clés + « Abidjan » / « Côte d'Ivoire »,
  résultats Google ciblés Côte d'Ivoire (`gl: ci`). Clé gratuite (2 500 requêtes) sur serper.dev, puis :
  `python -m radar enable-source serper` et `SERPER_API_KEY` dans `.env` et dans les secrets GitHub.
  (L'ancienne source `google_cse` est obsolète : Google ferme cette API le 1er janvier 2027.)
- **Alertes e-mail** : sur LinkedIn, Indeed, etc., créez vos alertes avec le lieu **Côte d'Ivoire** / **Abidjan** (et Sénégal, Cameroun…).
- **Flux RSS** : `python -m radar discover-feeds www.exemple.ci` cherche et teste les flux d'un site, puis affiche la ligne à coller dans `config/sources.yaml`.
- **Tableau de bord et rapports** : filtre « Zone géographique », indicateurs « Côte d'Ivoire » et « Côte d'Ivoire + Afrique ».

## Sites qui refusent les robots
Certains sites (par ex. Emploi.ci) répondent « HTTP 403 » à tout accès automatique. Le radar ne contourne jamais cela. Deux voies légales :
alerte e-mail du site vers le Gmail dédié (les expéditeurs emploi.ci, goafricaonline.com, michaelpageafrica.com sont toujours surveillés) et recherche web (Serper).
