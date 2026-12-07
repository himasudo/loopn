// Turn Vite's dist/ into one self-contained page at ../loopn/web/index.html.
//
// `loopn serve` sends the page with a Content-Security-Policy that allows only a script and a style carrying
// that response's nonce, and nothing from anywhere else. So the bundle's script and stylesheet are inlined, and
// each gets nonce="__NONCE__", which the server replaces on every request.
import { readFileSync, writeFileSync, mkdirSync, readdirSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
const dist = resolve(here, "..", "dist");
const out = resolve(here, "..", "..", "loopn", "web", "index.html");

let html = readFileSync(join(dist, "index.html"), "utf8");
const asset = (ref) => readFileSync(join(dist, ref.replace(/^\.?\//, "")), "utf8");

const scripts = [...html.matchAll(/<script type="module"[^>]*\ssrc="([^"]+)"[^>]*><\/script>/g)];
const styles = [...html.matchAll(/<link rel="stylesheet"[^>]*\shref="([^"]+)"[^>]*>/g)];
if (scripts.length !== 1) throw new Error(`expected one script in dist/index.html, found ${scripts.length}`);
if (styles.length > 1) throw new Error(`expected at most one stylesheet, found ${styles.length}`);

for (const [tag, ref] of styles) {
  const css = asset(ref).replace(/<\/style/gi, "<\\/style");
  html = html.replace(tag, () => `<style nonce="__NONCE__">${css}</style>`);
}
for (const [tag, ref] of scripts) {
  const js = asset(ref).replace(/<\/script/gi, "<\\/script");
  // "<!--" followed by "<script" would put the HTML parser in a state where the closing tag does not end
  // the script. Rewriting either could change what the code means, so refuse instead.
  if (js.includes("<!--") && /<script/i.test(js)) throw new Error("the bundle has <!-- and <script; it cannot be inlined safely");
  html = html.replace(tag, () => `<script type="module" nonce="__NONCE__">${js}</script>`);
}
if (/<(script|link)[^>]+(src|href)="/.test(html)) throw new Error("a script or stylesheet was left outside the page");

const leftovers = readdirSync(join(dist, "assets")).filter((name) => !/\.(js|css)$/.test(name));
if (leftovers.length) throw new Error(`assets that would not be inlined: ${leftovers.join(", ")}`);

mkdirSync(dirname(out), { recursive: true });
writeFileSync(out, html);
console.log(`wrote ${out} (${(html.length / 1024).toFixed(0)} KiB)`);
