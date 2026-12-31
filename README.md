# Page personnelle

Page HTML privée, mise à jour automatiquement par GitHub Actions. Les données publiées sont chiffrées (AES-256) et
illisibles sans mot de passe.

Deux secrets sont nécessaires dans *Settings > Secrets and variables > Actions* :

| Nom | Contenu |
|---|---|
| `PROPLINE_API_KEY` | votre clé API |
| `SITE_PASSWORD` | le mot de passe de la page, 12 caractères minimum |

N'écrivez jamais ces valeurs dans un fichier : ce dépôt est public.
