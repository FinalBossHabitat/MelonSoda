FROM denoland/deno:bin-2.9.9 AS deno
FROM python:3.12-slim AS mixer
WORKDIR /build
RUN apt-get update && apt-get install -y --no-install-recommends g++ make
COPY Makefile .
COPY audio/pcm.cpp audio/
RUN make native && python -c "from audio._pcm import mix_frames; assert len(mix_frames()) == 3840"

FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY --from=deno /deno /usr/local/bin/deno
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
RUN deno --version && python -m yt_dlp --version && python -c "import yt_dlp_ejs" && python -m pip check
COPY . .
COPY --from=mixer /build/audio/_pcm*.so ./audio/

CMD ["python", "main.py"]
