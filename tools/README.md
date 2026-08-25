# 컨퍼런스 콜 녹취 도구

컨콜 녹음(mp3 등)을 Whisper 로 전사해서 Word 녹취록으로 만드는 파이프라인이다.

```
오디오 ──▶ transcribe_call.py ──▶ *.json / *.txt ──▶ build_transcript_docx.js ──▶ *.docx
```

## 1. 모델 준비

전사 모델은 `.github/workflows/fetch-asr-model.yml` 이 GitHub Actions 러너에서
OpenAI Whisper 를 CTranslate2 int8 로 변환해 이 저장소의 릴리스
(`asr-models-v1`)에 올려둔다. 원격 개발 환경에서 huggingface.co 로 나가는
egress 가 막혀 있어도 릴리스 자산은 받을 수 있기 때문이다.

```bash
BASE=https://github.com/sjh991126/analyst-chat/releases/download/asr-models-v1
curl -sSL "$BASE/whisper-large-v3-turbo-ct2-int8.tar.gz" -o turbo.tar.gz
tar -xzf turbo.tar.gz          # ./whisper-large-v3-turbo-ct2-int8/
```

`whisper-large-v3-ct2-int8.tar.gz`(정확도 우선)도 같은 릴리스에 있다.
CPU 4 스레드 기준 turbo 는 실시간 대비 약 4배, large-v3 는 약 1배로 돈다.

워크플로는 `workflow_dispatch` 로 다시 돌릴 수 있다.

## 2. 전사

```bash
pip install faster-whisper
python tools/transcribe_call.py CALL.mp3 \
    --model ./whisper-large-v3-turbo-ct2-int8 \
    --out call --threads 4
```

- Silero VAD 로 무음을 걸러내고, 40분 이상 녹음에서 반복 환각이 생기지 않도록
  `condition_on_previous_text=False` 로 돈다.
- 결과: `call.json`(세그먼트+타임스탬프+신뢰도), `call.txt`(타임스탬프 평문).
- 파일 두 개를 동시에 돌릴 때는 `--threads 2` 씩 나눠 주는 편이 전체 시간이 짧다.

## 3. Word 녹취록

```bash
npm install docx
NODE_PATH=$PWD/node_modules node tools/build_transcript_docx.js config.json
```

`config.json`:

```json
{
  "transcript": "call.json",
  "output": "녹취록.docx",
  "title": "OOO 컨퍼런스 콜 녹취록",
  "subtitle": "2026-08-25 · 46분",
  "sourceFile": "CALL.mp3",
  "recordedOn": "2026-08-25",
  "generatedOn": "2026-08-25",
  "summary": ["핵심 내용 1", "핵심 내용 2"],
  "notes": "자동 전사 고지 문구"
}
```

한국어 발언과 영어 순차통역이 섞인 녹음이면 한글 비율로 문단 언어를 판정해서
영어 통역 문단은 들여쓰기 + 회색 이탤릭으로 구분해 준다.
