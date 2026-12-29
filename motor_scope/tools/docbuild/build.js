// Markdown (subset) -> DOCX + HTML (for PDF)
const fs = require('fs');
const path = require('path');
const {
  Document, Packer, Paragraph, TextRun, HeadingLevel, Table, TableRow, TableCell,
  WidthType, ShadingType, BorderStyle, AlignmentType, LevelFormat, Footer,
  PageNumber, TableOfContents, PageBreak,
} = require('docx');

const [, , mdPath, docxOut, htmlOut] = process.argv;
const md = fs.readFileSync(mdPath, 'utf8').replace(/\r\n/g, '\n');
const lines = md.split('\n');

const FONT = 'Malgun Gothic';
const MONO = 'Consolas';
const PAGE_W = 11906, MARGIN = 1134; // A4, 2 cm margins
const CONTENT_W = PAGE_W - MARGIN * 2;

// ---------- block parser ----------
function parseBlocks() {
  const blocks = [];
  let i = 0;
  while (i < lines.length) {
    const l = lines[i];
    if (/^```/.test(l)) {
      const lang = l.slice(3).trim();
      const buf = []; i++;
      while (i < lines.length && !/^```/.test(lines[i])) buf.push(lines[i++]);
      i++; blocks.push({ t: 'code', lang, lines: buf }); continue;
    }
    if (/^#{1,6} /.test(l)) {
      const m = l.match(/^(#+) (.*)$/);
      blocks.push({ t: 'h', level: m[1].length, text: m[2] }); i++; continue;
    }
    if (/^---+\s*$/.test(l)) { blocks.push({ t: 'hr' }); i++; continue; }
    if (/^\|/.test(l)) {
      const rows = [];
      while (i < lines.length && /^\|/.test(lines[i])) {
        const r = lines[i].trim().replace(/^\|/, '').replace(/\|$/, '').split('|').map(c => c.trim());
        if (!r.every(c => /^:?-+:?$/.test(c))) rows.push(r);
        i++;
      }
      blocks.push({ t: 'table', rows }); continue;
    }
    if (/^> ?/.test(l)) {
      const buf = [];
      while (i < lines.length && /^>/.test(lines[i])) { buf.push(lines[i].replace(/^> ?/, '')); i++; }
      // split quote into paragraphs on blank quote lines
      const paras = []; let cur = [];
      for (const b of buf) {
        if (b.trim() === '') { if (cur.length) paras.push(cur); cur = []; }
        else if (/^- /.test(b)) { if (cur.length) paras.push(cur); paras.push(['• ' + b.slice(2)]); cur = []; }
        else cur.push(b);
      }
      if (cur.length) paras.push(cur);
      blocks.push({ t: 'quote', paras: paras.map(p => p) }); continue;
    }
    const li = l.match(/^(\s*)(-|\d+\.) (.*)$/);
    if (li) {
      const items = [];
      while (i < lines.length) {
        const m = lines[i].match(/^(\s*)(-|\d+\.) (.*)$/);
        if (!m) break;
        items.push({ level: m[1].length >= 2 ? 1 : 0, ordered: m[2] !== '-', num: parseInt(m[2]) || 1, text: m[3] });
        i++;
      }
      blocks.push({ t: 'list', items }); continue;
    }
    if (l.trim() === '') { i++; continue; }
    const buf = [];
    while (i < lines.length && lines[i].trim() !== '' && !/^(#|\||```|> ?|---|\s*(-|\d+\.) )/.test(lines[i])) buf.push(lines[i++]);
    blocks.push({ t: 'p', text: buf.join(' ') });
  }
  return blocks;
}
const blocks = parseBlocks();

// ---------- inline ----------
function inlineTokens(text) {
  const toks = [];
  const re = /(\*\*([^*]+)\*\*|`([^`]+)`)/g;
  let last = 0, m;
  while ((m = re.exec(text))) {
    if (m.index > last) toks.push({ s: text.slice(last, m.index) });
    if (m[2] !== undefined) toks.push({ s: m[2], b: true });
    else toks.push({ s: m[3], code: true });
    last = re.lastIndex;
  }
  if (last < text.length) toks.push({ s: text.slice(last) });
  return toks;
}
function runs(text, opt = {}) {
  return inlineTokens(text).map(t => new TextRun({
    text: t.s, bold: t.b || opt.bold, font: t.code ? MONO : FONT,
    size: opt.size || (t.code ? 19 : 21), color: opt.color || (t.code ? 'B03A2E' : undefined),
  }));
}
const esc = s => s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
function inlineHtml(text) {
  return inlineTokens(text).map(t => t.b ? `<strong>${esc(t.s)}</strong>` : t.code ? `<code>${esc(t.s)}</code>` : esc(t.s)).join('');
}

// ---------- DOCX ----------
const border = { style: BorderStyle.SINGLE, size: 4, color: 'A0A7B4' };
const cellBorders = { top: border, bottom: border, left: border, right: border };

function colWidths(rows) {
  const n = Math.max(...rows.map(r => r.length));
  const len = Array(n).fill(4);
  rows.forEach(r => r.forEach((c, j) => { len[j] = Math.max(len[j], Math.min([...c].reduce((a, ch) => a + (ch.charCodeAt(0) > 255 ? 2 : 1), 0), 60)); }));
  const tot = len.reduce((a, b) => a + b, 0);
  const w = len.map(x => Math.max(900, Math.floor(CONTENT_W * x / tot)));
  const s = w.reduce((a, b) => a + b, 0);
  w[w.length - 1] += CONTENT_W - s;
  return w;
}

const children = [];
let firstH1 = true;
let skipToc = false;
let listInst = 0;
for (const b of blocks) {
  if (b.t === 'h') {
    if (b.level === 1 && firstH1) {
      firstH1 = false;
      children.push(new Paragraph({ heading: HeadingLevel.TITLE, children: runs(b.text, { size: 36, bold: true, color: '1F3864' }) }));
      continue;
    }
    if (b.text === '목차') { // replace manual TOC with a Word TOC
      children.push(new Paragraph({ heading: HeadingLevel.HEADING_1, children: runs('목차') }));
      children.push(new TableOfContents('목차', { hyperlink: true, headingStyleRange: '1-2' }));
      children.push(new Paragraph({ children: [new PageBreak()] }));
      skipToc = true; continue;
    }
    const lv = [null, HeadingLevel.HEADING_1, HeadingLevel.HEADING_1, HeadingLevel.HEADING_2, HeadingLevel.HEADING_3][b.level] || HeadingLevel.HEADING_3;
    children.push(new Paragraph({ heading: lv, children: runs(b.text) }));
  } else if (b.t === 'p') {
    children.push(new Paragraph({ spacing: { after: 120 }, children: runs(b.text) }));
  } else if (b.t === 'hr') {
    // section separator: skip in docx (headings carry structure)
  } else if (b.t === 'list') {
    if (skipToc) { skipToc = false; continue; }
    listInst++;
    for (const it of b.items) {
      const ref = it.ordered ? (b.items[0].num > 1 && it.level === 0 ? `num${b.items[0].num}` : 'num') : 'bul';
      children.push(new Paragraph({
        numbering: { reference: ref, level: it.level, instance: listInst },
        spacing: { after: 60 }, children: runs(it.text),
      }));
    }
  } else if (b.t === 'quote') {
    for (const p of b.paras) {
      children.push(new Paragraph({
        shading: { type: ShadingType.CLEAR, fill: 'FFF4E5', color: 'auto' },
        border: { left: { style: BorderStyle.SINGLE, size: 24, color: 'E69500', space: 6 } },
        indent: { left: 200 }, spacing: { after: 80 },
        children: runs(p.join(' ')),
      }));
    }
  } else if (b.t === 'code') {
    b.lines.forEach((ln, k) => children.push(new Paragraph({
      shading: { type: ShadingType.CLEAR, fill: 'F2F4F7', color: 'auto' },
      spacing: { after: k === b.lines.length - 1 ? 160 : 0, line: 260 },
      children: [new TextRun({ text: ln.length ? ln : ' ', font: { ascii: MONO, hAnsi: MONO, eastAsia: FONT }, size: 17 })],
    })));
  } else if (b.t === 'table') {
    const w = colWidths(b.rows);
    const n = w.length;
    children.push(new Table({
      width: { size: CONTENT_W, type: WidthType.DXA }, columnWidths: w,
      rows: b.rows.map((r, ri) => new TableRow({
        tableHeader: ri === 0,
        children: Array.from({ length: n }, (_, j) => new TableCell({
          width: { size: w[j], type: WidthType.DXA }, borders: cellBorders,
          margins: { top: 60, bottom: 60, left: 100, right: 100 },
          shading: ri === 0 ? { type: ShadingType.CLEAR, fill: 'DCE6F2', color: 'auto' } : undefined,
          children: [new Paragraph({ children: runs(r[j] || '', { bold: ri === 0, size: 19 }) })],
        })),
      })),
    }));
    children.push(new Paragraph({ spacing: { after: 120 }, children: [] }));
  }
}

const doc = new Document({
  creator: 'motor_scope',
  title: 'GiJCY-0618 미세모터 검사기 한국어 상세 매뉴얼',
  styles: {
    default: { document: { run: { font: FONT, size: 21 } } },
    paragraphStyles: [
      { id: 'Title', name: 'Title', basedOn: 'Normal', next: 'Normal', run: { font: FONT, size: 36, bold: true, color: '1F3864' }, paragraph: { spacing: { before: 0, after: 240 }, keepNext: true } },
      { id: 'Heading1', name: 'Heading 1', basedOn: 'Normal', next: 'Normal', quickFormat: true, run: { font: FONT, size: 30, bold: true, color: '1F3864' }, paragraph: { spacing: { before: 360, after: 160 }, keepNext: true, outlineLevel: 0, border: { bottom: { style: BorderStyle.SINGLE, size: 8, color: '1F3864', space: 4 } } } },
      { id: 'Heading2', name: 'Heading 2', basedOn: 'Normal', next: 'Normal', quickFormat: true, run: { font: FONT, size: 25, bold: true, color: '2E5597' }, paragraph: { spacing: { before: 240, after: 120 }, keepNext: true, outlineLevel: 1 } },
      { id: 'Heading3', name: 'Heading 3', basedOn: 'Normal', next: 'Normal', quickFormat: true, run: { font: FONT, size: 22, bold: true, color: '404040' }, paragraph: { spacing: { before: 200, after: 80 }, keepNext: true, outlineLevel: 2 } },
    ],
  },
  numbering: {
    config: [
      { reference: 'bul', levels: [
        { level: 0, format: LevelFormat.BULLET, text: '•', alignment: AlignmentType.LEFT, style: { paragraph: { indent: { left: 400, hanging: 240 } } } },
        { level: 1, format: LevelFormat.BULLET, text: '–', alignment: AlignmentType.LEFT, style: { paragraph: { indent: { left: 800, hanging: 240 } } } } ] },
      { reference: 'num', levels: [
        { level: 0, format: LevelFormat.DECIMAL, text: '%1.', alignment: AlignmentType.LEFT, style: { paragraph: { indent: { left: 400, hanging: 300 } } } },
        { level: 1, format: LevelFormat.DECIMAL, text: '%2)', alignment: AlignmentType.LEFT, style: { paragraph: { indent: { left: 800, hanging: 300 } } } } ] },
      ...[2, 3, 4, 5, 6, 7, 8, 9].map(n => ({ reference: `num${n}`, levels: [
        { level: 0, format: LevelFormat.DECIMAL, text: '%1.', start: n, alignment: AlignmentType.LEFT, style: { paragraph: { indent: { left: 400, hanging: 300 } } } } ] })),
    ],
  },
  features: { updateFields: true },
  sections: [{
    properties: { page: { size: { width: PAGE_W, height: 16838 }, margin: { top: MARGIN, bottom: MARGIN, left: MARGIN, right: MARGIN } } },
    footers: { default: new Footer({ children: [new Paragraph({ alignment: AlignmentType.CENTER, children: [
      new TextRun({ text: 'GiJCY-0618 한국어 매뉴얼  ·  ', font: FONT, size: 16, color: '808080' }),
      new TextRun({ children: [PageNumber.CURRENT], font: FONT, size: 16, color: '808080' }) ] })] }) },
    children,
  }],
});

// ---------- HTML ----------
let html = [];
let firstH1h = true;
for (let k = 0; k < blocks.length; k++) {
  const b = blocks[k];
  if (b.t === 'h') {
    if (b.level === 1 && firstH1h) { firstH1h = false; html.push(`<h1 class="title">${inlineHtml(b.text)}</h1>`); continue; }
    const lv = Math.min(b.level, 4);
    const cls = b.level === 2 && /^\d+\./.test(b.text) ? ' class="chapter"' : '';
    html.push(`<h${lv}${cls}>${inlineHtml(b.text)}</h${lv}>`);
  } else if (b.t === 'p') html.push(`<p>${inlineHtml(b.text)}</p>`);
  else if (b.t === 'hr') { }
  else if (b.t === 'list') {
    const tag = b.items[0].ordered ? 'ol' : 'ul';
    let out = `<${tag}${b.items[0].num > 1 ? ` start="${b.items[0].num}"` : ''}>`;
    let inSub = false;
    b.items.forEach((it, idx) => {
      if (it.level === 1 && !inSub) { out = out.replace(/<\/li>$/, ''); out += '<ul>'; inSub = true; }
      if (it.level === 0 && inSub) { out += '</ul></li>'; inSub = false; }
      out += `<li>${inlineHtml(it.text)}</li>`;
    });
    if (inSub) out += '</ul></li>';
    html.push(out + `</${tag}>`);
  } else if (b.t === 'quote') html.push(`<blockquote>${b.paras.map(p => `<p>${inlineHtml(p.join(' '))}</p>`).join('')}</blockquote>`);
  else if (b.t === 'code') html.push(`<pre>${esc(b.lines.join('\n'))}</pre>`);
  else if (b.t === 'table') {
    html.push('<table><thead><tr>' + b.rows[0].map(c => `<th>${inlineHtml(c)}</th>`).join('') + '</tr></thead><tbody>' +
      b.rows.slice(1).map(r => '<tr>' + r.map(c => `<td>${inlineHtml(c)}</td>`).join('') + '</tr>').join('') + '</tbody></table>');
  }
}
const css = `
@page { size: A4; margin: 18mm 16mm 18mm 16mm; }
body { font-family: 'Malgun Gothic', sans-serif; font-size: 10pt; line-height: 1.55; color: #222; }
h1.title { font-size: 20pt; color: #1F3864; margin: 0 0 10pt; }
h2 { font-size: 15pt; color: #1F3864; border-bottom: 1.5pt solid #1F3864; padding-bottom: 3pt; margin: 18pt 0 8pt; break-after: avoid; }
h2.chapter { break-before: page; }
h3 { font-size: 12pt; color: #2E5597; margin: 13pt 0 6pt; break-after: avoid; }
h4 { font-size: 10.5pt; margin: 10pt 0 4pt; break-after: avoid; }
p { margin: 0 0 6pt; }
table { border-collapse: collapse; width: 100%; margin: 4pt 0 10pt; font-size: 9pt; break-inside: auto; }
tr { break-inside: avoid; }
th, td { border: 0.75pt solid #A0A7B4; padding: 3pt 5pt; vertical-align: top; text-align: left; }
th { background: #DCE6F2; }
code { font-family: Consolas, monospace; font-size: 8.8pt; color: #B03A2E; background: #F4F4F4; padding: 0 2pt; }
pre { font-family: Consolas, 'Malgun Gothic', monospace; font-size: 8.3pt; background: #F2F4F7; border: 0.75pt solid #D5D9E0; padding: 6pt 8pt; white-space: pre; line-height: 1.35; break-inside: avoid; }
blockquote { margin: 6pt 0 10pt; padding: 5pt 9pt; background: #FFF4E5; border-left: 3pt solid #E69500; break-inside: avoid; }
blockquote p { margin: 2pt 0; }
ul, ol { margin: 0 0 8pt; padding-left: 18pt; }
li { margin: 1pt 0; }
li.sub { margin-left: 16pt; list-style-type: circle; }
`;
fs.writeFileSync(htmlOut, `<!DOCTYPE html><html lang="ko"><head><meta charset="utf-8"><title>GiJCY-0618 한국어 상세 매뉴얼</title><style>${css}</style></head><body>${html.join('\n')}</body></html>`);

// remove the manual TOC list from docx children: rebuild by filtering is complex; handled by skipping below
Packer.toBuffer(doc).then(buf => { fs.writeFileSync(docxOut, buf); console.log('ok', docxOut, htmlOut); });
