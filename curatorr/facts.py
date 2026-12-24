"""What a file really is. The video stream itself is the truth, the container is only what somebody wrote down."""
import os
import re
from fractions import Fraction

from . import tools
from .langs import norm

TEXT = {"subrip", "ass", "ssa", "webvtt", "mov_text", "text"}
IMAGE = {"hdmv_pgs_subtitle", "dvd_subtitle", "dvb_subtitle", "xsub"}
PQ, HLG = "smpte2084", "arib-std-b67"
_UNKNOWN = (None, "", "unknown", "unspecified", "reserved")


def _num(v):
    try:
        return round(float(Fraction(str(v))), 6)
    except (ValueError, ZeroDivisionError):
        return None


def _length(s, tags):
    """How long one track is: its own DURATION tag in MKV, the stream's in MP4."""
    m = re.match(r"(\d+):(\d\d):(\d\d(?:\.\d+)?)", tags.get("duration") or tags.get("duration-eng") or "")
    return int(m[1]) * 3600 + int(m[2]) * 60 + float(m[3]) if m else float(s["duration"]) if s.get("duration") else None


def _frame_data(frame: dict) -> dict:
    out: dict = {"mastering": None, "light": None, "hdr10plus": False, "dv_rpu": False}
    for s in frame.get("side_data_list", []) or []:
        t = s.get("side_data_type", "")
        if t.startswith("Mastering display"):
            m = {k: _num(s.get(k)) for k in ("red_x", "red_y", "green_x", "green_y", "blue_x", "blue_y", "white_point_x",
                                             "white_point_y", "min_luminance", "max_luminance")}
            if m["max_luminance"]:
                out["mastering"] = m
        elif t.startswith("Content light level"):
            if s.get("max_content") or s.get("max_average"):
                out["light"] = {"max_cll": s.get("max_content", 0), "max_fall": s.get("max_average", 0)}
        elif "2094-40" in t or "HDR10+" in t:
            out["hdr10plus"] = True
        elif "Dolby Vision" in t:
            out["dv_rpu"] = True
    return out


def hdr_name(v: dict) -> str:
    """SDR, HDR10, HDR10+, HLG, or Dolby Vision with what it falls back to."""
    dv = v.get("dv")
    if dv or v.get("dv_rpu"):
        p, c = (dv or {}).get("profile"), (dv or {}).get("compat")
        if p == 5 or (dv and c == 0):
            return "Dolby Vision"
        base = {2: "SDR", 4: "HLG"}.get(c, "HDR10+" if v.get("hdr10plus") else "HDR10")
        return f"Dolby Vision {base}"
    if v.get("transfer") == HLG:
        return "HLG"
    if v.get("hdr10plus"):
        return "HDR10+"
    if v.get("transfer") == PQ or v.get("mastering"):
        return "HDR10"
    return "SDR"


def audio_name(s: dict) -> str:
    c, p = s.get("codec_name", ""), (s.get("profile") or "")
    if c == "truehd":
        return "TrueHD Atmos" if "Atmos" in p else "TrueHD"
    if c == "eac3":
        return "DD+ Atmos" if "Atmos" in p else "DD+"
    if c == "dts":
        return {"DTS-HD MA": "DTS-HD MA", "DTS-HD HRA": "DTS-HD HRA", "DTS Express": "DTS Express", "DTS-ES": "DTS-ES"}.get(
            p, "DTS:X" if "X" in p.replace("Express", "") else "DTS")
    return {"ac3": "DD", "aac": "AAC", "flac": "FLAC", "opus": "Opus", "mp3": "MP3", "mp2": "MP2", "vorbis": "Vorbis"}.get(
        c, "PCM" if c.startswith("pcm") else "WMA" if c.startswith("wma") else c.upper())


def read(path: str, frames=True) -> dict:
    """One look at the file: its headers and the first picture. Reads a few megabytes."""
    st = os.stat(path)
    d = tools.ffprobe(path, "-show_format", "-show_streams", "-show_chapters")
    fmt, streams = d.get("format", {}), d.get("streams", [])
    mkv = {}
    if "matroska" in fmt.get("format_name", ""):
        mkv = tools.identify(path)
    tracks = {t["id"]: t for t in mkv.get("tracks", [])}
    title = next((v for k, v in fmt.get("tags", {}).items() if k.lower() == "title"), None)
    extra = {}
    if mkv:        # ffprobe shows a TITLE tag in place of the real title field
        real = mkv.get("container", {}).get("properties", {}).get("title")
        if title and title != real:
            extra["TITLE"] = title
        title = real
    f = {"path": path, "size": st.st_size, "mtime_ns": st.st_mtime_ns, "nlink": st.st_nlink,
         "container": "mkv" if mkv else "mp4" if "mp4" in fmt.get("format_name", "") else fmt.get("format_name", "?").split(",")[0],
         "duration": float(fmt.get("duration") or 0), "bitrate": int(fmt.get("bit_rate") or 0),
         "title": title,
         "tags": {**extra, **{k.upper(): v for k, v in fmt.get("tags", {}).items()
                  if k.lower() not in ("title", "encoder", "creation_time", "major_brand", "minor_version", "compatible_brands")}},
         "chapters": len(d.get("chapters", [])), "attachments": len(mkv.get("attachments", [])),
         "attachment_bytes": sum(a.get("size", 0) for a in mkv.get("attachments", [])),
         "video": None, "audio": [], "subtitles": [], "statistics": False}
    for s in streams:
        disp, tags = s.get("disposition", {}), {k.lower(): v for k, v in s.get("tags", {}).items()}
        kind, i = s.get("codec_type"), s["index"]
        prop = tracks.get(i, {}).get("properties", {})
        base = {"index": i, "codec": s.get("codec_name"), "language": norm(tags.get("language")), "tag": tags.get("language"),
                "name": prop.get("track_name") or tags.get("title") or tags.get("handler_name") if mkv else None,
                "default": bool(disp.get("default")), "forced": bool(disp.get("forced")),
                "length": _length(s, tags), "bytes": int(tags.get("number_of_bytes") or tags.get("number_of_bytes-eng") or 0) or None,
                "bitrate": int(s.get("bit_rate") or tags.get("bps") or tags.get("bps-eng") or 0) or None}
        if kind == "video" and not disp.get("attached_pic") and not f["video"]:
            bits = 12 if "12" in (s.get("pix_fmt") or "") else 10 if "10" in (s.get("pix_fmt") or "") else 8
            v = {**base, "profile": s.get("profile"), "width": s.get("width"), "height": s.get("height"), "bits": bits,
                 "aspect": s.get("sample_aspect_ratio") if s.get("sample_aspect_ratio") not in (None, "0:1", "1:1") else None,
                 "fps": _num(s.get("avg_frame_rate")) or _num(s.get("r_frame_rate")),
                 "interlaced": s.get("field_order") not in (None, "progressive", "unknown"),
                 "transfer": s.get("color_transfer"), "primaries": s.get("color_primaries"), "matrix": s.get("color_space"),
                 "range": s.get("color_range"), "dv": None,
                 # what is written in the container, whatever the stream says
                 "header": {"transfer": prop.get("color_transfer_characteristics"), "primaries": prop.get("color_primaries"),
                            "matrix": prop.get("color_matrix_coefficients"), "max_cll": prop.get("max_content_light"),
                            "max_fall": prop.get("max_frame_light"), "max_luminance": prop.get("max_luminance")}}
            for sd in s.get("side_data_list", []) or []:
                if "DOVI" in sd.get("side_data_type", ""):
                    v["dv"] = {"profile": sd.get("dv_profile"), "level": sd.get("dv_level"),
                               "compat": sd.get("dv_bl_signal_compatibility_id"), "el": bool(sd.get("el_present_flag"))}
            for k in ("transfer", "primaries", "matrix", "range"):
                if v[k] in _UNKNOWN:
                    v[k] = None
            f["statistics"] = bool(base["bytes"])
            f["video"] = v
        elif kind == "audio":
            f["audio"].append({**base, "format": audio_name(s), "channels": s.get("channels"), "layout": s.get("channel_layout"),
                               "original": bool(prop.get("flag_original") or disp.get("original")),
                               "commentary": bool(disp.get("comment") or "comment" in (base["name"] or "").lower()),
                               "described": bool(disp.get("visual_impaired") or "descri" in (base["name"] or "").lower())})
        elif kind == "subtitle":
            f["subtitles"].append({**base, "text": s.get("codec_name") in TEXT, "image": s.get("codec_name") in IMAGE,
                                   "hi": bool(disp.get("hearing_impaired")), "count": int(tags.get("number_of_frames") or
                                                                                         tags.get("number_of_frames-eng") or 0) or None})
    v = f["video"]
    if v and frames:
        fr = tools.ffprobe(path, "-select_streams", "v:0", "-read_intervals", "%+#1", "-show_frames").get("frames", [])
        v.update(_frame_data(fr[0] if fr else {}))
        for k, src in (("transfer", "color_transfer"), ("primaries", "color_primaries"), ("matrix", "color_space")):
            if not v[k] and fr and fr[0].get(src) not in _UNKNOWN:
                v[k] = fr[0][src]
        v["hdr"] = hdr_name(v)
        if v["fps"] and v["width"] and f["duration"]:
            rate = v["bitrate"] or max(0, f["bitrate"] - sum(a["bitrate"] or 0 for a in f["audio"]))
            v["bpp"] = round(rate / (v["width"] * v["height"] * v["fps"]), 4)
    return f


def disk_of(path) -> str | None:
    """Which disk a file is on, when the server tells (Unraid does). Lets work be done one disk at a time."""
    try:
        return os.getxattr(path, "system.LOCATION").decode()
    except (OSError, AttributeError):
        return None
