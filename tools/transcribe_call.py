"""컨퍼런스 콜 녹음(mp3 등)을 faster-whisper 로 전사한다.

모델은 huggingface 가 아니라 이 저장소의 릴리스 자산(CTranslate2 int8)에서 받아
로컬 디렉터리로 지정한다. 결과는 JSON(세그먼트+타임스탬프)과 평문 텍스트로 저장한다.

사용법:
    python tools/transcribe_call.py AUDIO --model MODEL_DIR --out OUT_PREFIX [--threads 2]
"""
import argparse
import json
import os
import sys
import time

from faster_whisper import WhisperModel


def parse_args(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("audio", help="입력 오디오 파일")
    p.add_argument("--model", required=True, help="CTranslate2 모델 디렉터리")
    p.add_argument("--out", required=True, help="출력 파일 prefix (.json/.txt 가 붙는다)")
    p.add_argument("--threads", type=int, default=2, help="CTranslate2 CPU 스레드 수")
    p.add_argument("--language", default="ko")
    p.add_argument("--beam-size", type=int, default=5)
    p.add_argument("--initial-prompt", default=None)
    p.add_argument(
        "--compute-type",
        default="int8",
        help="int8 / int8_float32 / float32 등 CTranslate2 compute type",
    )
    p.add_argument("--clip-start", type=float, default=None, help="벤치마크용: 시작 초")
    p.add_argument("--clip-end", type=float, default=None, help="벤치마크용: 종료 초")
    return p.parse_args(argv)


def hhmmss(seconds):
    seconds = max(0, int(round(seconds)))
    return f"{seconds // 3600:02d}:{seconds % 3600 // 60:02d}:{seconds % 60:02d}"


def main(argv=None):
    args = parse_args(argv)

    model = WhisperModel(
        args.model,
        device="cpu",
        compute_type=args.compute_type,
        cpu_threads=args.threads,
    )

    clip_timestamps = "0"
    if args.clip_start is not None:
        clip_timestamps = [args.clip_start, args.clip_end if args.clip_end else 0.0]

    started = time.time()
    segments, info = model.transcribe(
        args.audio,
        language=args.language,
        beam_size=args.beam_size,
        vad_filter=True,
        vad_parameters={"min_silence_duration_ms": 500, "speech_pad_ms": 200},
        # 46분짜리 장문에서 반복 환각(loop)이 나는 걸 막으려고 이전 텍스트를 조건으로 쓰지 않는다.
        condition_on_previous_text=False,
        initial_prompt=args.initial_prompt,
        clip_timestamps=clip_timestamps,
    )
    print(
        f"[{os.path.basename(args.audio)}] language={info.language} "
        f"prob={info.language_probability:.2f} duration={info.duration:.0f}s",
        file=sys.stderr,
        flush=True,
    )

    out = []
    for seg in segments:
        out.append(
            {
                "id": seg.id,
                "start": round(seg.start, 3),
                "end": round(seg.end, 3),
                "text": seg.text.strip(),
                "avg_logprob": round(seg.avg_logprob, 4),
                "no_speech_prob": round(seg.no_speech_prob, 4),
                "compression_ratio": round(seg.compression_ratio, 4),
            }
        )
        elapsed = time.time() - started
        print(
            f"  {hhmmss(seg.start)}  x{seg.end / elapsed:5.2f}rt  {seg.text.strip()[:70]}",
            file=sys.stderr,
            flush=True,
        )

    elapsed = time.time() - started
    payload = {
        "audio": os.path.abspath(args.audio),
        "model": os.path.abspath(args.model),
        "compute_type": args.compute_type,
        "language": info.language,
        "language_probability": info.language_probability,
        "duration": info.duration,
        "elapsed_seconds": round(elapsed, 1),
        "segments": out,
    }
    with open(args.out + ".json", "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=1)
    with open(args.out + ".txt", "w", encoding="utf-8") as f:
        for seg in out:
            f.write(f"[{hhmmss(seg['start'])}] {seg['text']}\n")

    print(
        f"done: {len(out)} segments, {elapsed:.0f}s wall "
        f"({info.duration / elapsed:.2f}x realtime) -> {args.out}.json/.txt",
        file=sys.stderr,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
