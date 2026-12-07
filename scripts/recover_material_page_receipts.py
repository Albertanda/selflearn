"""Register existing PDF page evidence in an ordinary material without running recognition.

Run with python -m scripts.recover_material_page_receipts --help. Input paths are
local administrator inputs. The API never accepts filesystem paths.
"""

import argparse
import json
from pathlib import Path

from deeptutor.subjects import material_page_evidence as evidence
from deeptutor.subjects import material_reader


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--subject", required=True)
    parser.add_argument("--material", required=True)
    parser.add_argument(
        "--source-sha256", required=True, help="Full hash of the originally sent PDF"
    )
    modes = parser.add_subparsers(dest="operation", required=True)
    visual = modes.add_parser("transcript", help="Import a complete full-page visual receipt")
    visual.add_argument("receipt", type=Path)
    visual.add_argument("--receipt-sha256", required=True)
    miner = modes.add_parser("layout", help="Import an unmodified MinerU result directory")
    miner.add_argument("raw", type=Path)
    miner.add_argument("--upload", type=Path, required=True, help="Exact uploaded PDF or PDF part")
    miner.add_argument("--upload-sha256", required=True)
    miner.add_argument(
        "--first",
        type=int,
        default=1,
        help="Physical page of the original at the start of this part",
    )
    miner.add_argument(
        "--pages", nargs="+", type=int, required=True, help="Physical pages of the original"
    )
    local = modes.add_parser("local-layout", help="Import a pixel-bound Paddle layout receipt")
    local.add_argument("receipt", type=Path)
    local.add_argument("--receipt-sha256", required=True)
    local.add_argument("--page-identity", type=Path, required=True)
    local.add_argument("--model-config", type=Path, required=True)
    args = parser.parse_args(argv)
    _, record, _ = material_reader.get_material(args.subject, args.material)
    if record.get("deleted") or args.source_sha256 != record.get("sha256"):
        parser.error("original has been removed or replaced")
    if args.operation == "layout":
        result = evidence.import_layout(
            args.subject,
            record,
            raw=args.raw,
            upload=args.upload,
            upload_sha256=args.upload_sha256,
            first=args.first,
            pages=args.pages,
        )
    elif args.operation == "transcript":
        result = evidence.import_visual(
            args.subject, record, args.receipt, receipt_sha256=args.receipt_sha256
        )
    else:
        result = evidence.import_local_layout(
            args.subject,
            record,
            args.receipt,
            page_identity=json.loads(args.page_identity.read_text()),
            model=json.loads(args.model_config.read_text()),
            receipt_sha256=args.receipt_sha256,
        )
    print(json.dumps(result))


if __name__ == "__main__":
    main()
