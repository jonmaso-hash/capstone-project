// REHEARSAL ONLY (runner side): open one report page in headless Chrome over the DevTools protocol, write its
// rendered text (document.body.innerText, the grader's designed input) and print it with Page.printToPDF (the same
// call the staging prints used).  node cdp_page.mjs <debug_port> <url> <text_out> <pdf_out>
import fs from 'fs';
const [port, url, textOut, pdfOut] = process.argv.slice(2);
const tabs = await (await fetch(`http://127.0.0.1:${port}/json/list`)).json();
const tab = tabs.find(x => x.type === 'page');
const ws = new WebSocket(tab.webSocketDebuggerUrl);
await new Promise(r => ws.onopen = r);
let id = 0; const pending = {};
ws.onmessage = m => { const d = JSON.parse(m.data); if (d.id && pending[d.id]) { pending[d.id](d); delete pending[d.id]; } };
const send = (method, params = {}) => new Promise(r => { const i = ++id; pending[i] = r; ws.send(JSON.stringify({id: i, method, params})); });
const evaluate = async e => (await send('Runtime.evaluate', {expression: e, returnByValue: true})).result?.result?.value;
const sleep = ms => new Promise(r => setTimeout(r, ms));
await send('Page.enable');
await send('Page.navigate', {url});
for (let i = 0; i < 120 && await evaluate('document.readyState') !== 'complete'; i++) await sleep(500);
await sleep(2000);
const text = await evaluate('document.body.innerText');
fs.writeFileSync(textOut, text || '');
const pdf = await send('Page.printToPDF', {printBackground: true, preferCSSPageSize: true});
if (pdf.result?.data) fs.writeFileSync(pdfOut, Buffer.from(pdf.result.data, 'base64'));
console.log(JSON.stringify({title: await evaluate('document.title'), chars: (text || '').length, pdf: !!pdf.result?.data}));
ws.close(); process.exit(0);
