// Display-only safety helpers for SUB-MAT1 material previews.
//
// The stored text is never mutated.  These functions only prepare a rendering
// copy so Markdown image syntax cannot start an outbound request before a user
// clicks anything.

const IMAGE_MARKUP = /!\[([^\]]*)\]\((?:\\.|[^()\s]|\([^)]*\))*(?:\s+["'][^"']*["'])?\)/g;
const IMAGE_REFERENCE = /!\[([^\]]*)\]\[[^\]]*\]/g;
// `$5 and $10` is a pair of currency amounts, not an inline formula.  Escape
// the delimiters only for this unambiguous pair shape (or an amount ending a
// sentence); real formulas such as `$2x+1$` and `$5$` are left untouched.
const CURRENCY_PAIR = /\$(\d[\d,]*(?:\.\d+)?)(?=\s|[,，.。;；:：!?！？]|$)/g;

function protectCurrencyOutsideMath(piece: string): string {
  const matches = [...piece.matchAll(CURRENCY_PAIR)];
  if (!matches.length) return piece;
  const first = matches[0];
  const afterIndex = (first.index ?? 0) + first[0].length;
  const after = piece.slice(afterIndex);
  const next = after.trimStart()[0] ?? "";
  const clearlyCurrency = matches.length >= 2
    || /^[,，.。;；:：!?！？]$/.test(after[0] ?? "")
    || (Boolean(next) && !/[+\-*/=<>^_(){}\\[\]]/.test(next));
  if (!clearlyCurrency) return piece;
  return piece.replace(CURRENCY_PAIR, (_match, amount: string) => `\\$${amount}`);
}

export function sanitizeSubjectMarkdown(content: string): string {
  const lines = String(content ?? "").split("\n");
  let inFence = false;
  const out: string[] = [];
  for (const line of lines) {
    if (/^\s*(```|~~~)/.test(line)) {
      inFence = !inFence;
      out.push(line);
      continue;
    }
    if (inFence) {
      out.push(line);
      continue;
    }
    const pieces = line.split(/(`+[^`]*`+)/g);
    out.push(
      pieces
        .map((piece, index) => {
          if (index % 2 === 1) return piece;
          return protectCurrency(piece)
            .replace(IMAGE_MARKUP, (_match, alt: string) => `[图片已阻止${alt ? `：${alt}` : ""}]`)
            .replace(IMAGE_REFERENCE, (_match, alt: string) => `[图片已阻止${alt ? `：${alt}` : ""}]`);
        })
        .join(""),
    );
  }
  return out.join("\n");
}


// Protect paired math first, so "$5 + x$ and $10 + y$" are never
// mistaken for two currency amounts. Delimiters cannot border whitespace.
function protectCurrency(piece: string): string {
  const spans = piece.split(/((?<!\\)\\\([\s\S]*?\\\)|(?<!\\)\\\[[\s\S]*?\\\]|(?<!\\)\$\$[\s\S]*?\$\$|(?<!\\)\$(?![\s$])(?:\\.|[^$\n])*?[^\s\\$]\$(?![\d$])|(?<!\\)\$[^\s\\$]\$(?![\d$]))/g);
  return spans.map((span, index) => index % 2 ? span : protectCurrencyOutsideMath(span)).join("");
}
