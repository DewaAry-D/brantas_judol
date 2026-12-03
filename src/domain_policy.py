"""Kebijakan domain terpusat untuk dorker, snowball, dan judge."""

from __future__ import annotations

LINKBIO_DOMAINS = frozenset(
    {
        "heylink.me",
        "linktr.ee",
        "s.id",
        "biolinky.co",
        "lynkid.id",
        "lynk.id",
        "campsite.bio",
        "taplink.cc",
        "bio.link",
        "beacons.ai",
        "instabio.cc",
        "msha.ke",
        "carrd.co",
        "solo.to",
        "direct.me",
        "allmylinks.com",
        "linkr.bio",
        "desty.page",
        "bit.ly",
        "tinyurl.com",
        "cutt.ly",
        "rebrand.ly",
        "shorturl.at",
        "rb.gy",
        "t.ly",
        "gg.gg",
        "is.gd",
        "ow.ly",
    }
)

DOMAIN_BLACKLIST = frozenset(
    {
        # Portal Berita & Media
        "detik.com",
        "kompas.com",
        "liputan6.com",
        "tribunnews.com",
        "cnnindonesia.com",
        "cnbcnews.com",
        "cnbcindonesia.com",
        "tempo.co",
        "antara.news",
        "antaranews.com",
        "kumparan.com",
        "idntimes.com",
        "suara.com",
        "merdeka.com",
        "viva.co.id",
        "okezone.com",
        "sindonews.com",
        "jpnn.com",
        "republika.co.id",
        "tirto.id",
        # Forum, Q&A, & Media Sosial Umum
        "zhihu.com",
        "reddit.com",
        "quora.com",
        "stackexchange.com",
        "stackoverflow.com",
        "kaskus.co.id",
        "facebook.com",
        "fb.com",
        "instagram.com",
        "twitter.com",
        "x.com",
        "tiktok.com",
        "youtube.com",
        "youtu.be",
        "linkedin.com",
        "pinterest.com",
        "medium.com",
        "blogger.com",
        # Situs Utilitas, Teknologi, Regulator, Marketplace & CDN
        "microsoft.com",
        "support.microsoft.com",
        "google.com",
        "google.co.id",
        "googleapis.com",
        "gstatic.com",
        "googletagmanager.com",
        "fonts.googleapis.com",
        "fonts.gstatic.com",
        "apple.com",
        "apps.apple.com",
        "play.google.com",
        "github.com",
        "wikipedia.org",
        "wikimedia.org",
        "yahoo.com",
        "yahoo.co.jp",
        "bing.com",
        "duckduckgo.com",
        "scribd.com",
        "shopee.co.id",
        "tokopedia.com",
        "lazada.co.id",
        "blibli.com",
        "bukalapak.com",
        "calculator.com",
        "png2pdf.com",
        "games.co.id",
        "playvalorant.com",
        "medscape.com",
        "digitalspy.com",
        "orange.fr",
        "kominfo.go.id",
        "komdigi.go.id",
        "ojk.go.id",
        "bi.go.id",
        "cloudflare.com",
        "jsdelivr.net",
        "unpkg.com",
        "cdnjs.cloudflare.com",
        "w3.org",
        "schema.org",
        "wordpress.org",
        "livechatinc.com",
        "tawk.to",
        # Platform Chat, Streaming, Toko APK & Audit Tambahan
        "baidu.com",
        "zybang.com",
        "proxysite.com",
        "fandom.com",
        "wiki.gg",
        "tenforums.com",
        "gtaforum.pl",
        "juraforum.de",
        "researchgate.net",
        "apkpure.net",
        "apkpure.com",
        "uptodown.com",
        "softonic.com",
        "bilibili.tv",
        "hukumonline.com",
        "ddtc.co.id",
        "whatsapp.com",
        "wa.me",
        "api.whatsapp.com",
        "meta.com",
        "t.me",
        "telegram.me",
        "line.me",
        "discord.gg",
        "discord.com",
        "twitch.tv",
        "kick.com",
        "lc.chat",
        "direct.lc.chat",
        "zendesk.com",
        # Situs Review, Forum Bonus & Afiliasi Kasino
        "lcb.org",
        "lcb.it",
        "lcbonus.fr",
        "askgamblers.com",
        "wizardofodds.com",
        "worldcasinodirectory.com",
        "casinobonusstreak.com",
        "realmoneyaction.com",
        "casino-online.com",
        "casino-on-line.com",
        "gpwa.org",
        "casino.guru",
        "casino.org",
    }
)

GOV_EDU_SUFFIXES: tuple[str, ...] = (
    ".go.id",
    ".ac.id",
    ".sch.id",
    ".desa.id",
    ".gov",
    ".edu",
)


def host_matches(host: str, domain_set: frozenset[str]) -> bool:
    """Kembalikan True jika host persis atau merupakan subdomain dari domain_set (O(jumlah label))."""
    lowered = (host or "").lower().strip(".")
    if not lowered:
        return False
    if lowered in domain_set:
        return True
    idx = lowered.find(".")
    while idx != -1:
        if lowered[idx + 1 :] in domain_set:
            return True
        idx = lowered.find(".", idx + 1)
    return False


def is_blacklisted_domain(host: str) -> bool:
    """Kembalikan True jika host atau induk domainnya masuk DOMAIN_BLACKLIST."""
    return host_matches(host, DOMAIN_BLACKLIST)


def is_linkbio_domain(host: str) -> bool:
    """Kembalikan True jika host merupakan domain link-in-bio atau URL shortener."""
    return host_matches(host, LINKBIO_DOMAINS)


def is_judge_blocked_domain(host: str) -> bool:
    """Kembalikan True jika host ditolak langsung sebelum fetch/AI di Judge (blacklist + linkbio)."""
    return is_blacklisted_domain(host) or is_linkbio_domain(host)


def is_gov_edu_domain(host: str) -> bool:
    """Kembalikan True jika host berakhiran domain pemerintah/pendidikan."""
    lowered = (host or "").lower().strip(".")
    if not lowered:
        return False
    return any(lowered == suffix.lstrip(".") or lowered.endswith(suffix) for suffix in GOV_EDU_SUFFIXES)
