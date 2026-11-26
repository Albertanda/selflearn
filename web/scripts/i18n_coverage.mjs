// Unlike parity, this checks keys referenced by code, including plural forms.
import fs from "node:fs";
import path from "node:path";
import ts from "typescript";
import { createInstance } from "i18next";

const webRoot = process.cwd();
const resources = Object.fromEntries(["en", "zh"].map((language) => [language, {
  app: JSON.parse(fs.readFileSync(path.join(webRoot, "locales", language, "app.json"), "utf8")),
}]));
const i18n = createInstance();
await i18n.init({ resources, defaultNS: "app", keySeparator: false, nsSeparator: false, fallbackLng: false });

function files(directory) {
  return fs.readdirSync(directory, { withFileTypes: true }).flatMap((entry) => {
    const name = path.join(directory, entry.name);
    return entry.isDirectory() ? files(name) : /\.[tj]sx?$/.test(name) ? [name] : [];
  });
}

const missing = [];
let calls = 0;
for (const directory of ["app", "components", "lib", "context", "hooks"]) {
  for (const file of files(path.join(webRoot, directory))) {
    const source = ts.createSourceFile(file, fs.readFileSync(file, "utf8"), ts.ScriptTarget.Latest, true);
    function visit(node) {
      if (ts.isCallExpression(node) && /^(?:t|i18n\.t)$/.test(node.expression.getText(source))
          && node.arguments[0] && ts.isStringLiteralLike(node.arguments[0])) {
        calls += 1;
        const key = node.arguments[0].text;
        const options = node.arguments[1];
        const counted = options && ts.isObjectLiteralExpression(options)
          && options.properties.some((property) => ts.isPropertyAssignment(property) && property.name.getText(source) === "count");
        for (const lng of ["en", "zh"]) {
          for (const count of counted ? [0, 1, 2] : [undefined]) {
            if (!i18n.exists(key, { lng, ...(count === undefined ? {} : { count }) })) {
              missing.push(`${path.relative(webRoot, file)}:${source.getLineAndCharacterOfPosition(node.getStart()).line + 1} [${lng}] ${key}`);
              break;
            }
          }
        }
      }
      ts.forEachChild(node, visit);
    }
    visit(source);
  }
}
if (missing.length) {
  console.error(missing.join("\n"));
  process.exitCode = 1;
} else {
  console.log(`[i18n:coverage] OK (${calls} literal translation calls, en + zh)`);
}
