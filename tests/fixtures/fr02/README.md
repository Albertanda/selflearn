# FR-02 synthetic OLE fixtures

`mtef_v5.ole` is a minimal MathType MTEF v5 Equation Native sample from the
MIT-licensed mathtypejx fixture set (pinned commit in `requirements/formula.txt`).

`mtef_v3.ole` is a 3584-byte Compound File container created by replacing the
`Equation Native` stream of that same minimal OLE skeleton with a synthetic
MTEF v3 stream generated from the MIT-licensed document-equation-migration
decoder's test builder. The 28-byte EQNOLEFILEHDR declares the 48-byte MTEF payload. The zero tail is required by the fixed-size OLE stream
slot and is not used to infer equation structure.

These files are test-only, contain no user course material, and do not claim
real-provider recognition accuracy. Licenses/notices are adjacent.
