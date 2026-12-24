"""Activer / désactiver une source dans config/sources.yaml sans réécrire le fichier (commentaires conservés)."""
from __future__ import annotations

import re
from pathlib import Path

import yaml

TEMPLATES = {
    "serper": '''
  - name: serper
    kind: websearch
    zone: 4
    priority: 1
    enabled: false
    config:
      max_queries: 30          # 2 500 requêtes gratuites : ~29 par cycle de 48 h
      gl: ci                   # résultats Google ciblés Côte d'Ivoire
      hl: fr
      fetch_pages: false
    note: "Recherche web ciblée Afrique (SERPER_API_KEY, 2 500 requêtes gratuites)."
''',
}


class SourceEditError(ValueError):
    pass


def set_enabled(path: Path, name: str, enabled: bool = True) -> str:
    text = path.read_text(encoding="utf-8")
    if not re.search(rf"^\s*-\s*name:\s*{re.escape(name)}\s*$", text, re.M):
        if name not in TEMPLATES:
            raise SourceEditError(f"Source inconnue : {name}. Sources disponibles : "
                                  + ", ".join(sorted(set(re.findall(r"^\s*-\s*name:\s*(\S+)", text, re.M)) | set(TEMPLATES))))
        text = text.rstrip("\n") + "\n" + TEMPLATES[name]
    lines = text.split("\n")
    start = next(i for i, l in enumerate(lines) if re.match(rf"^\s*-\s*name:\s*{re.escape(name)}\s*$", l))
    end = next((i for i in range(start + 1, len(lines)) if re.match(r"^\s*-\s*name:", lines[i])), len(lines))
    for i in range(start + 1, end):
        m = re.match(r"^(\s*enabled:\s*)(true|false)(.*)$", lines[i])
        if m:
            old = m.group(2)
            lines[i] = f"{m.group(1)}{'true' if enabled else 'false'}{m.group(3)}"
            break
    else:
        raise SourceEditError(f"Ligne « enabled » introuvable pour {name}.")
    new_text = "\n".join(lines)
    data = yaml.safe_load(new_text)                      # on vérifie que le fichier reste valide avant d'écrire
    entry = next(s for s in data["sources"] if s["name"] == name)
    if bool(entry["enabled"]) != enabled:
        raise SourceEditError("Modification non appliquée.")
    path.with_suffix(".yaml.bak").write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
    path.write_text(new_text, encoding="utf-8")
    return "activée" if enabled else "désactivée"
