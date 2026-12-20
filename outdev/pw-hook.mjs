// node --import: scripts that import 'playwright' get this server's copy, the only one that matches the installed browser.
import { register } from 'node:module';
const hook = `export async function resolve(s, c, next) {
  return next(s, /^playwright(-core)?$/.test(s) ? { ...c, parentURL: 'file:///opt/pw/x.mjs' } : c); }`;
register('data:text/javascript,' + encodeURIComponent(hook));
