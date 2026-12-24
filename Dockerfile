FROM python:3.13-slim-trixie
RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg mkvtoolnix gosu tini tzdata util-linux \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt ./
RUN apt-get update && apt-get install -y --no-install-recommends gcc libc6-dev \
 && pip install --no-cache-dir -r requirements.txt \
 && apt-get purge -y gcc libc6-dev && apt-get autoremove -y && rm -rf /var/lib/apt/lists/*
COPY curatorr ./curatorr
COPY docker/entrypoint.sh /entrypoint.sh
# Fail the build rather than ship an image that lacks a tool the rules depend on.
RUN chmod +x /entrypoint.sh && ffsubsync --version && mkvmerge -V && mkvpropedit -V && mkvextract -V \
 && ffmpeg -hide_banner -bsfs | grep -qx hevc_metadata && ffmpeg -hide_banner -bsfs | grep -qx h264_metadata \
 && python -c "import curatorr.web, py3langid; assert py3langid.classify('Var har du varit hela natten?')[0] == 'sv'"
ENV CURATORR_CONFIG=/config PYTHONUNBUFFERED=1 PUID=99 PGID=100
VOLUME ["/config"]
EXPOSE 8622
HEALTHCHECK --interval=60s --timeout=5s --start-period=20s CMD python -c "import urllib.request as u; u.urlopen('http://127.0.0.1:8622/api/health')"
ENTRYPOINT ["/usr/bin/tini", "--", "/entrypoint.sh"]
CMD ["uvicorn", "curatorr.web:app", "--host", "0.0.0.0", "--port", "8622", "--no-access-log"]
