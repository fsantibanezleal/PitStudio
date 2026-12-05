// T-018-117 [red] · FR-018-93: a table scrolls horizontally inside its card instead of being cut at the card edge (batch 3 live check:
// two tables were cut). Every `<table>` the app renders sits inside an element with the `tableWrap` class (overflow-x: auto), which
// the test reads from the source files, and the class has that rule in the style sheet of the module that uses it.
// Oracle: the rule of the FR (a structural property of the source, no reference implementation).
import { readdirSync, readFileSync, statSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";

const ROOT = join(process.cwd(), "src");

function walk(dir: string): string[] {
  return readdirSync(dir).flatMap((name) => {
    const p = join(dir, name);
    return statSync(p).isDirectory() ? walk(p) : [p];
  });
}

const sources = walk(ROOT).filter(
  (f) => f.endsWith(".tsx") && !f.includes(".test.") && !f.includes("generated"),
);

describe("FR-018-93 · tables scroll inside their card", () => {
  it("FR-018-93 · every <table> has a tableWrap wrapper within the three lines above it", () => {
    const bad: string[] = [];
    for (const f of sources) {
      const lines = readFileSync(f, "utf8").split(/\r?\n/);
      lines.forEach((line, i) => {
        if (!line.includes("<table")) return;
        if (/const \w+ = /.test(line) || /=\s*\($/.test(lines[i - 1] ?? "")) return; // a table kept in a variable and wrapped where it is drawn
        const above = lines.slice(Math.max(0, i - 3), i + 1).join("\n");
        if (!above.includes("tableWrap")) bad.push(`${f.slice(ROOT.length)}:${i + 1}`);
      });
    }
    expect(bad).toEqual([]);
  });

  it("FR-018-93 · the wrapper class scrolls horizontally in every style sheet that defines it", () => {
    const sheets = walk(ROOT).filter(
      (f) => f.endsWith(".module.css") && readFileSync(f, "utf8").includes(".tableWrap"),
    );
    expect(sheets.length).toBeGreaterThanOrEqual(2);
    for (const f of sheets) {
      const css = readFileSync(f, "utf8");
      const rule = /\.tableWrap\s*\{([^}]*)\}/.exec(css)?.[1] ?? "";
      expect(rule, f).toMatch(/overflow(-x)?:\s*(auto|scroll)/);
    }
  });
});
