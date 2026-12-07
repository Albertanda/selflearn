"""Preview a subject's v3 limit corrections. --apply writes only derived catalogs."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from deeptutor.services.parsing.formula_catalog_upgrade import migrate
from deeptutor.subjects import material_catalog


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--subject", required=True, help="existing subject ID")
    parser.add_argument("--apply", action="store_true", help="write the reviewed corrections to the active workspace")
    args = parser.parse_args()
    records, _, _ = material_catalog.effective_materials(args.subject)
    results = [migrate(args.subject, row, apply=args.apply) for row in records
               if Path(row["filename"]).suffix.lower() == ".pptx"]
    print(json.dumps(results, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
