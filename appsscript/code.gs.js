/**
 * Benchmark Java × Go (Claude) — web app (Apps Script, HtmlService) restrito a @contaazul.com.
 * Serve o infográfico (index.html, gerado por publish.mjs) e registra cada acesso numa planilha privada do Carlos,
 * no mesmo padrão do Code Metrics / Dora Watch (~/dev/DoraWatch/lab/codemetrics/appsscript/code.gs.js) e do Incidentes 2026.
 */
var CFG = {
  DOMAIN: 'contaazul.com',
  LOG_SHEET_ID: '12JMnWwc1lkKu_lG5jw3jeSCbfR_4Qq5CQe-l-Y8ygEM', // "Benchmark Java × Go (Claude) - acessos", aba Acessos
  TITULO: 'Java × Go | Benchmark de ERP e banking (Claude)',
};

function doGet() {
  var email = emailOk_();
  if (!email) return HtmlService.createHtmlOutput('Acesso restrito a @' + CFG.DOMAIN + '.');
  registrarAcesso_(email, 'abertura', '');
  return HtmlService.createHtmlOutputFromFile('index')
    .setTitle(CFG.TITULO)
    .addMetaTag('viewport', 'width=device-width, initial-scale=1');
}

/** Chamado pela página (google.script.run.registrar(evento, detalhe)), por exemplo ao trocar de escala ou exportar evidências. */
function registrar(evento, detalhe) {
  var email = emailOk_(); if (!email) return;
  registrarAcesso_(email, String(evento || '').slice(0, 40), String(detalhe || '').slice(0, 200));
}

/** Aba Acessos: Data/hora, E-mail, Evento, Detalhe. Falha aqui nunca derruba a página. */
function registrarAcesso_(email, evento, detalhe) {
  try { aba_('Acessos', ['Data/hora', 'E-mail', 'Evento', 'Detalhe']).appendRow([new Date(), email, evento, detalhe]); }
  catch (e) { console.warn('registro de acesso: ' + e); }
}
function aba_(nome, cabecalho) {
  var ss = SpreadsheetApp.openById(CFG.LOG_SHEET_ID), sh = ss.getSheetByName(nome);
  if (!sh) { sh = ss.insertSheet(nome); }
  if (sh.getLastRow() === 0) sh.appendRow(cabecalho);
  return sh;
}

function emailOk_() {
  var email = (Session.getActiveUser().getEmail() || '').toLowerCase();
  return email.slice(-('@' + CFG.DOMAIN).length) === '@' + CFG.DOMAIN ? email : '';
}

/** Rode pelo editor para autorizar a planilha e conferir a aba. */
function testarRegistro() {
  registrarAcesso_(Session.getActiveUser().getEmail(), 'teste', 'editor');
  console.log('ok: ' + SpreadsheetApp.openById(CFG.LOG_SHEET_ID).getName());
}
