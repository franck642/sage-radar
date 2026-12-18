# Sage Opportunity Radar (version légère gratuite)

Veille automatique d'opportunités Sage 100 / Sage X3, exécutée par GitHub Actions.

## Avancement
- [x] Phase 1 : structure, configuration, base SQLite, tests
- [x] Phase 2 : collecte (alertes Gmail, France Travail, Adzuna, RSS, recherche web). Sites africains : Phase 2b
- [x] Phase 3 : normalisation, vérification des liens et dates, pré-score
- [x] Phase 4 : analyse IA (Gemini) : résumé, score, compétences à mettre en avant
- [ ] Phase 5 : cycle automatique toutes les 48 h (GitHub Actions)
- [ ] Phase 6 : notifications Telegram et e-mail
- [ ] Phase 7 : tableau de bord (Streamlit)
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
