# Offline courseware holdout

The eight small, synthetic PDFs contain 24 physical pages. English, Chinese, six
raster-only pages, tables, STEM notation, diagrams, prose, source qualifiers,
and code are represented. The source definitions and page-located questions are
separate. Never pass questions or scores into OCR or draft assembly.

Run the following from the project root. `OUT` is an isolated directory. `BASE`
is a checkout of f9b8e5aef4026b46e7452996cd2e652b7e445cde. The PDF generator
uses DejaVu Sans and records its SHA256 and the PyMuPDF version. Both OCR
processes must see the *same* hashed images from the product renderer.

```bash
python tests/fixtures/courseware_holdout/render.py "$OUT/pdfs" > "$OUT/render.json"
python scripts/evaluate_courseware_holdout.py pixels "$OUT/pdfs" "$OUT/pixels"
python scripts/evaluate_courseware_holdout.py read --backend tesseract \
  --manifest "$OUT/pixels/pages.json" --out "$OUT/tesseract"
# In a separate, network-isolated PaddleOCR environment with the official local
# PP-DocLayoutV3 and PaddleOCR-VL-1.6 weights under $MODELS
CUDA_LAUNCH_BLOCKING=1 OMP_NUM_THREADS=1 FLAGS_cudnn_deterministic=True \
  FLAGS_fraction_of_gpu_memory_to_use=0.30 FLAGS_allocator_strategy=auto_growth \
  python scripts/evaluate_courseware_holdout.py read --backend paddle \
  --manifest "$OUT/pixels/pages.json" --out "$OUT/paddle" --models "$MODELS"

run_arm() {
  python tests/fixtures/courseware_holdout/replay.py --checkout "$1" \
    --pdf-root "$OUT/pdfs" --receipts "$OUT/tesseract/receipts.json" \
    --out "$OUT/$2.json" "${@:3}"
  python tests/fixtures/courseware_holdout/score.py "$OUT/$2.json" "$OUT/score-$2.json"
}
run_arm "$BASE" A
run_arm "$PWD" B
run_arm "$PWD" C --supplemental "$OUT/paddle/receipts.json"
```

The initial OCR is Tesseract with English and simplified Chinese language packs.
It is a reproducible shared input, so these results do not measure the configured
cloud model. Each arm uploads the PDFs to a temporary subject, freezes worker
scheduling, and executes the actual draft writer and selector. C supplies an
additional locally recognized page from the same pixels and retains the
existing full-page reading as primary. For a separate replacement sensitivity
study, replay the Paddle receipts as the primary OCR input. The answer checks
distinguish the default reading from any complete single alternative. They
assess only the fixed questions. Inspect the physical page and the actual text
when judging a new or contradictory reading.
