"""Language names and codes. Radarr and Sonarr use English names, files use ISO 639."""
_T = """English en eng|Swedish sv swe|Norwegian no nor nb nob nn nno|Danish da dan|Finnish fi fin|Icelandic is ice isl
German de ger deu|French fr fre fra|Spanish es spa|Spanish (Latino) es-419 spa es|Italian it ita|Portuguese pt por
Portuguese (Brazil) pt-br por pt|Dutch nl dut nld|Flemish nl-be nl dut nld|Polish pl pol|Czech cs cze ces|Slovak sk slo slk
Hungarian hu hun|Romanian ro rum ron|Bulgarian bg bul|Greek el gre ell|Turkish tr tur|Russian ru rus|Ukrainian uk ukr
Serbian sr srp|Croatian hr hrv|Bosnian bs bos|Slovenian sl slv|Macedonian mk mac mkd|Albanian sq alb sqi|Estonian et est
Latvian lv lav|Lithuanian lt lit|Hebrew he heb iw|Arabic ar ara|Persian fa per fas|Hindi hi hin|Bengali bn ben|Tamil ta tam
Telugu te tel|Malayalam ml mal|Kannada kn kan|Marathi mr mar|Urdu ur urd|Japanese ja jpn|Korean ko kor
Chinese zh chi zho cmn yue|Cantonese yue zh chi zho|Mandarin cmn zh chi zho|Thai th tha|Vietnamese vi vie|Indonesian id ind
Malay ms may msa|Tagalog tl tgl fil|Catalan ca cat|Basque eu baq eus|Galician gl glg|Afrikaans af afr|Georgian ka geo kat
Mongolian mn mon|Tibetan bo tib bod|Azerbaijani az aze|Uzbek uz uzb|Irish ga gle|Welsh cy wel cym|Latin la lat
Kazakh kk kaz|Armenian hy arm hye|Nepali ne nep|Khmer km khm|Romansh rm roh|Zulu zu zul|Northern Sami se sme"""
NAMES: dict[str, list[str]] = {}
for _row in _T.replace("\n", "|").split("|"):
    _p = _row.split()
    _i = next(i for i, w in enumerate(_p) if w.islower())
    NAMES[" ".join(_p[:_i])] = _p[_i:]
_SETS = {n: set(c) for n, c in NAMES.items()}


def norm(code: str | None) -> str | None:
    """One short code per language: 'swe', 'sv-SE' and 'Swedish' are all 'sv'. None for unknown."""
    if not code or code.lower() in ("und", "unknown", "mis", "mul", "zxx", "qaa", "original", "any"):
        return None
    if code in NAMES:
        return NAMES[code][0]
    c = code.lower()
    base = c.split("-")[0]
    for want in (c, base):
        for codes in NAMES.values():
            if want == codes[0]:
                return codes[0]
    for want in (c, base):
        for codes in NAMES.values():
            if want in codes:
                return codes[0]
    return base


def same(a, b) -> bool:
    """Whether two codes or names can mean the same language (Cantonese is also 'chi' in many files)."""
    a, b = norm(a), norm(b)
    if not a or not b:
        return False
    if a == b:
        return True
    return any(a == c[0] and b in c or b == c[0] and a in c for c in NAMES.values())


def three(code) -> str:
    n = norm(code)
    for codes in NAMES.values():
        if codes[0] == n:
            return next((c for c in codes if len(c) == 3), "und")
    return n if n and len(n) == 3 else "und"


def label(code) -> str:
    n = norm(code)
    return next((name for name, c in NAMES.items() if c[0] == n), code or "Unknown")
