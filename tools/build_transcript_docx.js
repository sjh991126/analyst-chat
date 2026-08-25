/**
 * transcribe_call.py 가 만든 세그먼트 JSON 을 Word(.docx) 녹취록으로 만든다.
 *
 *   node tools/build_transcript_docx.js config.json
 *
 * config.json 예:
 * {
 *   "transcript": "daeduk.json",
 *   "output": "대덕전자_컨퍼런스콜_녹취록.docx",
 *   "title": "대덕전자 컨퍼런스 콜 녹취록",
 *   "sourceFile": "Daeduk.mp3",
 *   "recordedOn": "2026-08-25",
 *   "summary": ["...", "..."],
 *   "notes": "..."
 * }
 */
const fs = require('fs');
const path = require('path');
const {
  Document, Packer, Paragraph, TextRun, HeadingLevel, AlignmentType,
  Table, TableRow, TableCell, WidthType, ShadingType, BorderStyle,
  Footer, PageNumber, LevelFormat, convertInchesToTwip,
} = require('docx');

const FONT = 'Malgun Gothic';
const CONTENT_WIDTH = 9026; // A4 - 1" margins, in DXA
const GAP_SECONDS = 2.0;
const MAX_PARAGRAPH_CHARS = 700;

function hhmmss(seconds) {
  const s = Math.max(0, Math.round(seconds));
  const pad = (n) => String(n).padStart(2, '0');
  return `${pad(Math.floor(s / 3600))}:${pad(Math.floor(s / 60) % 60)}:${pad(s % 60)}`;
}

/** 한글 음절 비율로 세그먼트 언어를 판정한다 (한국어 발언 / 영어 순차통역 구분용). */
function detectLang(text) {
  const hangul = (text.match(/[가-힣]/g) || []).length;
  const latin = (text.match(/[A-Za-z]/g) || []).length;
  if (hangul === 0 && latin === 0) return 'ko';
  return hangul >= latin * 0.35 ? 'ko' : 'en';
}

/** 세그먼트를 읽기 좋은 문단 단위로 묶는다. */
function groupSegments(segments) {
  const groups = [];
  let current = null;
  for (const seg of segments) {
    const text = (seg.text || '').trim();
    if (!text) continue;
    const lang = detectLang(text);
    const gap = current ? seg.start - current.end : 0;
    const tooLong = current && current.text.length + text.length > MAX_PARAGRAPH_CHARS;
    if (!current || current.lang !== lang || gap > GAP_SECONDS || tooLong) {
      current = { start: seg.start, end: seg.end, lang, text };
      groups.push(current);
    } else {
      current.text += ' ' + text;
      current.end = seg.end;
    }
  }
  return groups;
}

function metaRow(label, value) {
  const cell = (children, shaded, width) => new TableCell({
    width: { size: width, type: WidthType.DXA },
    shading: shaded ? { type: ShadingType.CLEAR, fill: 'F2F4F7' } : undefined,
    margins: { top: 60, bottom: 60, left: 120, right: 120 },
    children,
  });
  return new TableRow({
    children: [
      cell([new Paragraph({ children: [new TextRun({ text: label, bold: true, size: 19, font: FONT })] })], true, 2400),
      cell([new Paragraph({ children: [new TextRun({ text: value, size: 19, font: FONT })] })], false, 6626),
    ],
  });
}

function build(config) {
  const base = path.dirname(path.resolve(process.argv[2]));
  const data = JSON.parse(fs.readFileSync(path.resolve(base, config.transcript), 'utf8'));
  const groups = groupSegments(data.segments || []);

  const durationMin = Math.floor(data.duration / 60);
  const durationSec = Math.round(data.duration % 60);
  const koCount = groups.filter((g) => g.lang === 'ko').length;
  const enCount = groups.length - koCount;

  const children = [];

  children.push(new Paragraph({
    heading: HeadingLevel.TITLE,
    spacing: { after: 80 },
    children: [new TextRun({ text: config.title, bold: true, size: 40, font: FONT, color: '111827' })],
  }));
  children.push(new Paragraph({
    spacing: { after: 260 },
    border: { bottom: { style: BorderStyle.SINGLE, size: 6, color: 'D0D5DD', space: 6 } },
    children: [new TextRun({ text: config.subtitle || '', size: 20, font: FONT, color: '667085' })],
  }));

  children.push(new Table({
    columnWidths: [2400, 6626],
    width: { size: CONTENT_WIDTH, type: WidthType.DXA },
    rows: [
      metaRow('녹음 파일', config.sourceFile),
      metaRow('녹음 길이', `${durationMin}분 ${durationSec}초`),
      metaRow('녹음 일자', config.recordedOn || '미상'),
      metaRow('사용 언어', `한국어 발언 ${koCount}문단 / 영어 순차통역 ${enCount}문단`),
      metaRow('전사 엔진', 'OpenAI Whisper large-v3-turbo (CTranslate2 int8, CPU)'),
      metaRow('작성 일시', config.generatedOn),
    ],
  }));

  if (config.summary && config.summary.length) {
    children.push(new Paragraph({
      heading: HeadingLevel.HEADING_1,
      spacing: { before: 420, after: 140 },
      children: [new TextRun({ text: '요약', bold: true, size: 26, font: FONT, color: '111827' })],
    }));
    for (const line of config.summary) {
      children.push(new Paragraph({
        numbering: { reference: 'summary-bullets', level: 0 },
        spacing: { after: 90 },
        children: [new TextRun({ text: line, size: 21, font: FONT })],
      }));
    }
  }

  children.push(new Paragraph({
    heading: HeadingLevel.HEADING_1,
    spacing: { before: 420, after: 60 },
    children: [new TextRun({ text: '전체 녹취', bold: true, size: 26, font: FONT, color: '111827' })],
  }));
  children.push(new Paragraph({
    spacing: { after: 200 },
    children: [new TextRun({
      text: '타임스탬프는 녹음 파일 기준 경과 시간이다. 회색 이탤릭 문단은 같은 발언의 영어 순차통역이다.',
      size: 18, font: FONT, color: '667085', italics: true,
    })],
  }));

  for (const g of groups) {
    const isEn = g.lang === 'en';
    children.push(new Paragraph({
      spacing: { after: 140, line: 300 },
      indent: isEn ? { left: convertInchesToTwip(0.3) } : undefined,
      children: [
        new TextRun({ text: `[${hhmmss(g.start)}]  `, bold: true, size: 17, font: FONT, color: '98A2B3' }),
        new TextRun({ text: g.text, size: 21, font: FONT, italics: isEn, color: isEn ? '475467' : '101828' }),
      ],
    }));
  }

  children.push(new Paragraph({
    spacing: { before: 400 },
    border: { top: { style: BorderStyle.SINGLE, size: 6, color: 'D0D5DD', space: 8 } },
    children: [new TextRun({
      text: config.notes || '자동 음성 인식으로 생성한 녹취록이다. 고유명사·숫자는 원본 음성과 대조해 확인할 것.',
      size: 17, font: FONT, color: '667085', italics: true,
    })],
  }));

  return new Document({
    creator: 'Claude Code',
    title: config.title,
    description: '컨퍼런스 콜 자동 녹취록',
    numbering: {
      config: [{
        reference: 'summary-bullets',
        levels: [{
          level: 0,
          format: LevelFormat.BULLET,
          text: '•',
          alignment: AlignmentType.LEFT,
          style: { paragraph: { indent: { left: convertInchesToTwip(0.3), hanging: convertInchesToTwip(0.18) } } },
        }],
      }],
    },
    sections: [{
      properties: {},
      footers: {
        default: new Footer({
          children: [new Paragraph({
            alignment: AlignmentType.CENTER,
            children: [new TextRun({ children: [PageNumber.CURRENT], size: 17, font: FONT, color: '98A2B3' })],
          })],
        }),
      },
      children,
    }],
  });
}

async function main() {
  const configPath = process.argv[2];
  if (!configPath) {
    console.error('usage: node tools/build_transcript_docx.js config.json');
    process.exit(2);
  }
  const config = JSON.parse(fs.readFileSync(configPath, 'utf8'));
  const doc = build(config);
  const buffer = await Packer.toBuffer(doc);
  const out = path.resolve(path.dirname(path.resolve(configPath)), config.output);
  fs.writeFileSync(out, buffer);
  console.log(`wrote ${out} (${(buffer.length / 1024).toFixed(0)} KB)`);
}

main().catch((err) => { console.error(err); process.exit(1); });
