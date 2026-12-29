#!/usr/bin/env node
// Publica relatorio/infografico.html como web app do Apps Script (projeto "Benchmark Java × Go (Claude)", pasta appsscript/).
// Mesmo padrão do Code Metrics (Dora Watch) e do Incidentes 2026: o HtmlService do Apps Script passa os <script> por um
// removedor de comentários que não entende strings ("//", "/*" e "</" quebram a página só em produção), então todo script
// vai em base64 e é injetado no carregamento. Os eventos da página (troca de escala, exportação) são registrados via google.script.run.
//
// Uso (na raiz do projeto):
//   node orchestrator/publish.mjs          só monta appsscript/index.html.html
//   node orchestrator/publish.mjs --push   monta, clasp push e nova versão na implantação principal (mesma URL; cria na 1ª vez)
import { readFileSync, writeFileSync, existsSync, mkdirSync } from 'node:fs';
import { execFileSync } from 'node:child_process';
const ROOT = decodeURIComponent(new URL('..', import.meta.url).pathname).replace(/\/$/, ''), AS = `${ROOT}/appsscript`, CFGF = `${ROOT}/appsscript/deploy.json`;
const args = process.argv.slice(2), push = args.includes('--push');
const cfg = existsSync(CFGF) ? JSON.parse(readFileSync(CFGF, 'utf8')) : {};
if (!existsSync(`${AS}/.clasp.json`)) { console.error(`Falta o projeto em ${AS} (clasp create/clone).`); process.exit(1); }

// 1. página sempre fresca
execFileSync('python3', [`${ROOT}/orchestrator/report.py`], { stdio: ['ignore', 'ignore', 'inherit'] });
const page = readFileSync(`${ROOT}/relatorio/infografico.html`, 'utf8');
const hm = page.match(/<head[^>]*>([\s\S]*?)<\/head>/i), b0 = page.search(/<body[^>]*>/i), b1 = page.lastIndexOf('</body>');
if (!hm || b0 < 0 || b1 < 0) throw new Error('infografico.html sem <head>/<body>');
const head = hm[1].replace(/<meta\s+charset[^>]*>/gi, '').replace(/<meta\s+name=["']?viewport[^>]*>/gi, '').replace(/<title>[\s\S]*?<\/title>/gi, '');
let body = page.slice(page.indexOf('>', b0) + 1, b1);

// 2. registro de eventos da página (só existe no Apps Script; fora dele google.script não existe e nada acontece)
const hook = `
(function(){function reg(e,d){try{if(window.google&&google.script&&google.script.run)google.script.run.registrar(e,d);}catch(_){}}
window.addEventListener('load',function(){var s=document.getElementById('scale');if(s)s.addEventListener('change',function(){reg('escala',s.options[s.selectedIndex].text);});
var j=document.getElementById('dlJson');if(j)j.addEventListener('click',function(){reg('exportou','JSON');});
var c=document.getElementById('dlCsv');if(c)c.addEventListener('click',function(){reg('exportou','CSV');});});})();`;
body += `\n<script>${hook}</script>`;

// 3. montagem: scripts em base64
const b64 = (code) => Buffer.from(code, 'utf8').toString('base64');
const b64run = (code) => `(function(){var s=document.createElement("script");s.text=new TextDecoder().decode(Uint8Array.from(atob("${b64(code)}"),function(c){return c.charCodeAt(0)}));document.head.appendChild(s);})();`;
let enc = 0;
const html = (`<!DOCTYPE html>\n<html>\n<head>\n<base target="_top">\n${head.trim()}\n</head>\n<body>\n${body}\n</body>\n</html>\n`)
  .replace(/(<script(?![^>]*\bsrc\s*=)[^>]*>)([\s\S]*?)(<\/script>)/gi, (m, open, code, close) => { enc++; return open + b64run(code) + close; });
writeFileSync(`${AS}/index.html.html`, html);
console.log(`index.html.html: ${(html.length / 1e6).toFixed(2)} MB; ${enc} script(s) em base64.`);
if (!push) { console.log('Montado. Para publicar: --push'); process.exit(0); }

// 4. publicação
const man = JSON.parse(readFileSync(`${AS}/appsscript.json`, 'utf8'));
if (man.webapp?.access !== 'DOMAIN' || man.webapp?.executeAs !== 'USER_DEPLOYING') throw new Error('appsscript.json sem access DOMAIN + executeAs USER_DEPLOYING; publicação abortada.');
const clasp = (a) => execFileSync('clasp', a, { cwd: AS, encoding: 'utf8', stdio: ['ignore', 'pipe', 'inherit'] });
let id = cfg.deploymentId || null;
console.log('clasp push…'); clasp(['push', '-f']);
const desc = `Benchmark Java × Go (Claude) ${new Date().toISOString().slice(0, 16).replace('T', ' ')} UTC`;
const out = clasp(id ? ['deploy', '-i', id, '-d', desc] : ['deploy', '-d', desc]).trim(); console.log(out);
const m = out.match(/(AKfycb[A-Za-z0-9_-]+)\s+@(\d+)/);
if (!id) { if (!m) throw new Error('não consegui ler o id da implantação na saída do clasp'); id = cfg.deploymentId = m[1]; }
if (m) cfg.lastVersion = Number(m[2]);
cfg.url = `https://script.google.com/a/macros/contaazul.com/s/${id}/exec`;
writeFileSync(CFGF, JSON.stringify(cfg, null, 2) + '\n');
console.log(`Publicado (versão ${m ? m[2] : '?'}). Pode levar 2–3 min para aparecer.\nURL: ${cfg.url}`);
