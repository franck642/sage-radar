# Sage Opportunity Radar (version légère gratuite)

Veille automatique d'opportunités Sage 100 / Sage X3, exécutée par GitHub Actions.

## Avancement
- [x] Phase 1 : structure, configuration, base SQLite, tests
- [ ] Phase 2 : collecte (alertes Gmail, France Travail, Adzuna, recherche web, RSS)
- [ ] Phase 3 : normalisation, dédoublonnage, vérification des liens et dates
- [ ] Phase 4 : analyse IA (Gemini) et score de pertinence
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
