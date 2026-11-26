// Subject-only presentation of parser output. Code, stored Markdown, and raw HTML stay untouched.
type Node = {type: string; value?: string; children?: Node[]; data?: {hName: string}};

export function proseInFormula(value: string): string | null {
  const plain = value.replace(/\\boldsymbol\{\\mathit\{([A-Za-z])\}\}/g, "$1");
  if (!/^[A-Za-z][A-Za-z\s(),.'’?!:-]+$/.test(plain)) return null;
  const words = plain.match(/[A-Za-z]{3,}/g) ?? [];
  return words.length >= 3 && /\b(for|the|from|that|with|and|are|into|this|which|when|where|each|only|under|during)\b/i.test(plain)
    ? plain : null;
}

export function suspectSubscript(text: string): boolean {
  return /[a-z]{3,}<sub>[a-z],?<\/sub>/i.test(text);
}

export function remarkSubjectTypography() {
  function visit(node: Node) {
    if (node.type === "inlineMath" && node.value) {
      const prose = proseInFormula(node.value);
      if (prose) {
        node.type = "text";
        node.value = prose;
        delete node.data;
      }
    }
    if (!node.children) return;
    const out: Node[] = [];
    const stack: {tag: string; opener: Node; contents: Node[]}[] = [];
    const append = (child: Node) => (stack.at(-1)?.contents ?? out).push(child);
    for (const child of node.children) {
      visit(child);
      const tag = child.type === "html" && /^<(\/?)(em|strong|sub|sup)>$/i.exec(child.value ?? "");
      if (!tag) { append(child); continue; }
      const name = tag[2].toLowerCase();
      if (!tag[1]) { stack.push({tag: name, opener: child, contents: []}); continue; }
      if (stack.at(-1)?.tag !== name) { append(child); continue; }
      const frame = stack.pop()!;
      append({type: "subjectTypography", data: {hName: name}, children: frame.contents});
    }
    while (stack.length) {
      const frame = stack.pop()!;
      append(frame.opener);
      frame.contents.forEach(append);
    }
    node.children = out;
  }
  return visit;
}

type ReadingCell = {header: boolean; text: string};
export type ReadingPart = {text: string} | {rows: ReadingCell[][]};

function readTable(body: string): ReadingCell[][] | null {
  const rows: ReadingCell[][] = [];
  const row = /\s*<tr>([\s\S]*?)<\/tr>/giy;
  const cell = /\s*<(td|th)>([\s\S]*?)<\/\1>/giy;
  let end = 0;
  let cellCount = 0;
  while (end < body.trimEnd().length) {
    const match = row.exec(body);
    if (!match) return null;
    end = row.lastIndex;
    const members: ReadingCell[] = [];
    let pos = 0;
    cell.lastIndex = 0;
    while (pos < match[1].trimEnd().length) {
      const member = cell.exec(match[1]);
      if (!member || ++cellCount > 512 || /<\/?(?:table|tr|td|th)\b/i.test(member[2])) return null;
      pos = cell.lastIndex;
      members.push({header: member[1].toLowerCase() === "th", text: member[2].replace(/<br\s*\/?>/gi, "\n\n")});
    }
    if (!members.length) return null;
    rows.push(members);
  }
  return rows.length ? rows : null;
}

// Historical OCR sometimes describes chart axes using a simple HTML table.
// Parse only an entire attribute-free table and pass each cell to the usual safe text renderer.
export function readingParts(text: string): ReadingPart[] {
  if (!/^<table>\s*$/im.test(text)) return [{text}];
  const parts: ReadingPart[] = [], lines = text.split("\n");
  let start = 0, fence = "";
  for (let i = 0; i < lines.length; i++) {
    const marker = /^ {0,3}(`{3,}|~{3,})(.*)$/.exec(lines[i]);
    if (marker) {
      if (!fence) fence = marker[1];
      else if (marker[1][0] === fence[0] && marker[1].length >= fence.length && !marker[2].trim()) fence = "";
      continue;
    }
    if (fence || !/^<table>\s*$/i.test(lines[i])) continue;
    let last = i + 1;
    while (last < lines.length && !/^<\/table>\s*$/i.test(lines[last])) last++;
    if (last === lines.length) break;
    const rows = readTable(lines.slice(i+1,last).join("\n"));
    if (rows) {
      if (i > start) parts.push({text: lines.slice(start,i).join("\n")});
      parts.push({rows});
      start = last+1;
    }
    i = last;
  }
  if (start < lines.length) parts.push({text: lines.slice(start).join("\n")});
  return parts;
}
