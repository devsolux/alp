"""Language and texts of the few pages that Python renders itself.

These are the sign-in result pages and ``GET /dashboard``. The web UI has its own
catalog (``frontend/src/locales/translations.ts``); both use the same languages and
the same rule: a valid explicit choice, else the first supported language the browser
asks for, else English. The language belongs to one request; no global state holds it.
"""

from __future__ import annotations

import re
from html import escape

# Language ID -> tag for ``lang`` attributes and number formats. IDs as in
# ``LANGUAGES`` in ``frontend/src/lib/locale.ts``.
LANGUAGES = {
    "en": "en",
    "de": "de",
    "tr": "tr",
    "es": "es-ES",
    "fr": "fr",
    "ar": "ar",
}

_TAG = re.compile(r"([a-z]{2,8})(?:-[a-z0-9]{1,8})*", re.IGNORECASE)
_QUALITY = re.compile(r"q\s*=\s*([01](?:\.\d{0,3})?)", re.IGNORECASE)


def _supported(tag: str) -> str | None:
    match = _TAG.fullmatch(tag.strip())
    language = match[1].lower() if match else ""
    return language if language in LANGUAGES else None


def preferred_language(accept_language: str | None, choice: str | None = None) -> str:
    """The page language for one request.

    *choice* is an explicit language ID and wins when ALP has that language.
    *accept_language* is the request header: languages by weight, equal weights in
    the order given. ``q=0``, ``*`` and malformed entries are skipped.
    """
    if choice in LANGUAGES:
        return choice
    wanted: list[tuple[float, str]] = []
    for entry in (accept_language or "").split(","):
        tag, *parameters = entry.split(";")
        weight = 1.0
        if parameters:
            quality = _QUALITY.fullmatch(parameters[0].strip())
            if quality is None or len(parameters) > 1:
                continue
            weight = float(quality[1])
        language = _supported(tag)
        if language and 0 < weight <= 1:
            wanted.append((weight, language))
    # max() keeps the first of equal weights.
    return max(wanted, key=lambda item: item[0])[1] if wanted else "en"


def direction(language: str) -> str:
    """The ``dir`` attribute of a page in *language*."""
    return "rtl" if language == "ar" else "ltr"


# Message ID -> texts in the order of LANGUAGES. ``{name}`` is a value.
_TEXTS: dict[str, tuple[str, str, str, str, str, str]] = {
    # Sign-in result pages
    "connected": (
        "Connected!",
        "Verbunden!",
        "Bağlandı!",
        "¡Conectado!",
        "Connexion réussie !",
        "تم الاتصال!",
    ),
    "connected_text": (
        "You can close this tab and return to ALP.",
        "Du kannst diesen Tab schließen und zu ALP zurückkehren.",
        "Bu sekmeyi kapatıp ALP’ye dönebilirsin.",
        "Puedes cerrar esta pestaña y volver a ALP.",
        "Vous pouvez fermer cet onglet et revenir à ALP.",
        "يمكنك إغلاق علامة التبويب هذه والعودة إلى ALP.",
    ),
    "expired": (
        "Authorization Expired",
        "Anmeldung abgelaufen",
        "Yetkilendirmenin süresi doldu",
        "La autorización ha caducado",
        "Autorisation expirée",
        "انتهت صلاحية التفويض",
    ),
    "expired_text": (
        "This sign-in link is invalid or has expired. "
        "Start the connection again from ALP.",
        "Dieser Anmeldelink ist ungültig oder abgelaufen. "
        "Starte die Verbindung in ALP noch einmal.",
        "Bu oturum açma bağlantısı geçersiz veya süresi dolmuş. "
        "Bağlantıyı ALP’den yeniden başlat.",
        "Este enlace de inicio de sesión no es válido o ha caducado. "
        "Vuelve a iniciar la conexión desde ALP.",
        "Ce lien de connexion n’est pas valide ou a expiré. "
        "Relancez la connexion depuis ALP.",
        "رابط تسجيل الدخول هذا غير صالح أو انتهت صلاحيته. ابدأ الاتصال من جديد من ALP.",
    ),
    "failed": (
        "Authorization Failed",
        "Anmeldung fehlgeschlagen",
        "Yetkilendirme başarısız oldu",
        "Error de autorización",
        "Échec de l’autorisation",
        "فشل التفويض",
    ),
    "failed_text": (
        "Close this tab and try again.",
        "Schließe diesen Tab und versuche es noch einmal.",
        "Bu sekmeyi kapat ve yeniden dene.",
        "Cierra esta pestaña y vuelve a intentarlo.",
        "Fermez cet onglet, puis réessayez.",
        "أغلق علامة التبويب هذه ثم حاول مرة أخرى.",
    ),
    "exchange_failed": (
        "Token Exchange Failed",
        "Token-Austausch fehlgeschlagen",
        "Token değişimi başarısız oldu",
        "Error al intercambiar el token",
        "Échec de l’échange du jeton",
        "فشل تبادل الرمز المميز",
    ),
    "not_sign_in": (
        "Not a sign-in response",
        "Keine Antwort auf eine Anmeldung",
        "Bu bir oturum açma yanıtı değil",
        "Esto no es una respuesta de inicio de sesión",
        "Ce n’est pas une réponse de connexion",
        "هذه ليست استجابة تسجيل دخول",
    ),
    # GET /dashboard. {alp} is the product name.
    "dashboard": (
        "{alp} Usage Dashboard",
        "{alp}-Nutzungsübersicht",
        "{alp} Kullanım Panosu",
        "Panel de uso de {alp}",
        "Tableau de bord d’utilisation {alp}",
        "لوحة معلومات استخدام {alp}",
    ),
    "live": (
        "Live — refreshing every 5s",
        "Live – wird alle 5 s aktualisiert",
        "Canlı — 5 saniyede bir yenilenir",
        "En directo: se actualiza cada 5 s",
        "En direct : actualisation toutes les 5 s",
        "مباشر — يُحدَّث كل 5 ثوانٍ",
    ),
    "connection_error": (
        "Connection error — retrying…",
        "Verbindungsfehler – neuer Versuch …",
        "Bağlantı hatası — yeniden deneniyor…",
        "Error de conexión: reintentando…",
        "Erreur de connexion : nouvelle tentative…",
        "خطأ في الاتصال — تجري إعادة المحاولة…",
    ),
    "requests": (
        "Total Requests",
        "Anfragen insgesamt",
        "Toplam istek",
        "Solicitudes totales",
        "Total des requêtes",
        "إجمالي الطلبات",
    ),
    "requests_text": (
        "inference calls served locally",
        "lokal ausgeführte Inferenzaufrufe",
        "yerel olarak yanıtlanan çıkarım çağrıları",
        "llamadas de inferencia atendidas localmente",
        "appels d’inférence traités en local",
        "استدعاءات الاستدلال المنفذة محليًا",
    ),
    "prompt_tokens": (
        "Prompt Tokens",
        "Prompt-Token",
        "İstem token’ları",
        "Tokens del prompt",
        "Jetons du prompt",
        "رموز المطالبة",
    ),
    "prompt_tokens_text": (
        "input tokens processed",
        "verarbeitete Eingabe-Token",
        "işlenen girdi token’ları",
        "tokens de entrada procesados",
        "jetons d’entrée traités",
        "رموز الإدخال التي تمت معالجتها",
    ),
    "completion_tokens": (
        "Completion Tokens",
        "Antwort-Token",
        "Yanıt token’ları",
        "Tokens de la respuesta",
        "Jetons de la réponse",
        "رموز الإجابة",
    ),
    "completion_tokens_text": (
        "output tokens generated",
        "erzeugte Ausgabe-Token",
        "üretilen çıktı token’ları",
        "tokens de salida generados",
        "jetons de sortie générés",
        "رموز الإخراج التي تم توليدها",
    ),
    "total_tokens": (
        "Total Tokens",
        "Token insgesamt",
        "Toplam token",
        "Tokens totales",
        "Total des jetons",
        "إجمالي الرموز",
    ),
    "total_tokens_text": (
        "tokens kept on-device",
        "auf dem Gerät verbliebene Token",
        "cihazda kalan token’lar",
        "tokens que no han salido del dispositivo",
        "jetons restés sur l’appareil",
        "رموز بقيت على الجهاز",
    ),
    "token_count": (
        "{count} tokens",
        "{count} Token",
        "{count} token",
        "{count} tokens",
        "{count} jetons",
        "عدد الرموز: {count}",
    ),
    "same_tokens": (
        "The Same Tokens on Cloud Models",
        "Dieselben Token bei Cloud-Modellen",
        "Aynı token’lar bulut modellerinde",
        "Los mismos tokens en modelos en la nube",
        "Les mêmes jetons avec des modèles cloud",
        "الرموز نفسها على النماذج السحابية",
    ),
    "avoided": (
        "Energy & Compute Avoided",
        "Vermiedene Energie und Rechenleistung",
        "Önlenen enerji ve hesaplama",
        "Energía y cómputo evitados",
        "Énergie et calculs évités",
        "الطاقة والحوسبة الموفَّرتان",
    ),
    "energy": ("Energy", "Energie", "Enerji", "Energía", "Énergie", "الطاقة"),
    "compute": (
        "Compute",
        "Rechenleistung",
        "Hesaplama",
        "Cómputo",
        "Calcul",
        "الحوسبة",
    ),
    "energy_avoided": (
        "Energy Avoided",
        "Vermiedene Energie",
        "Önlenen enerji",
        "Energía evitada",
        "Énergie évitée",
        "الطاقة الموفَّرة",
    ),
    "energy_avoided_vs": (
        "Energy Avoided (vs {model})",
        "Vermiedene Energie (im Vergleich zu {model})",
        "Önlenen enerji ({model} ile karşılaştırma)",
        "Energía evitada (frente a {model})",
        "Énergie évitée (par rapport à {model})",
        "الطاقة الموفَّرة (مقارنةً بـ {model})",
    ),
    "energy_text": (
        "{energy} of cloud datacenter energy avoided",
        "{energy} Energie im Cloud-Rechenzentrum vermieden",
        "{energy} bulut veri merkezi enerjisi önlendi",
        "{energy} de energía de centros de datos en la nube evitados",
        "{energy} d’énergie de centre de données cloud évités",
        "طاقة مراكز البيانات السحابية الموفَّرة: {energy}",
    ),
    "flops_avoided": (
        "FLOPs Avoided",
        "Vermiedene FLOPs",
        "Önlenen FLOP",
        "FLOP evitados",
        "FLOP évités",
        "عمليات FLOP الموفَّرة",
    ),
    "flops_avoided_vs": (
        "FLOPs Avoided (vs {model})",
        "Vermiedene FLOPs (im Vergleich zu {model})",
        "Önlenen FLOP ({model} ile karşılaştırma)",
        "FLOP evitados (frente a {model})",
        "FLOP évités (par rapport à {model})",
        "عمليات FLOP الموفَّرة (مقارنةً بـ {model})",
    ),
    "flops_text": (
        "cloud compute operations not needed",
        "nicht benötigte Rechenoperationen in der Cloud",
        "gerek kalmayan bulut hesaplama işlemleri",
        "operaciones de cómputo en la nube que no han hecho falta",
        "opérations de calcul cloud non nécessaires",
        "عمليات حوسبة سحابية لم تكن ضرورية",
    ),
    "co2_saved": (
        "CO₂ Equivalent Saved",
        "Eingespartes CO₂-Äquivalent",
        "Önlenen CO₂ eşdeğeri",
        "CO₂ equivalente ahorrado",
        "Équivalent CO₂ économisé",
        "مكافئ CO₂ الموفَّر",
    ),
    "co2_text": (
        "based on US grid avg {factor} kg CO₂/kWh",
        "bei {factor} kg CO₂/kWh, dem Durchschnitt des US-Stromnetzes",
        "ABD şebeke ortalamasına göre: {factor} kg CO₂/kWh",
        "según la media de la red eléctrica de EE. UU.: {factor} kg CO₂/kWh",
        "d’après la moyenne du réseau électrique américain : {factor} kg CO₂/kWh",
        "استنادًا إلى متوسط شبكة الكهرباء الأمريكية: {factor} kg CO₂/kWh",
    ),
}


def page_texts(language: str) -> dict[str, str]:
    """Every page message in *language*, by message ID."""
    column = list(LANGUAGES).index(language)
    return {key: row[column] for key, row in _TEXTS.items()}


def result_page(
    language: str,
    title: str,
    message: str,
    *,
    ok: bool = False,
    close_after: int | None = None,
) -> str:
    """A sign-in result page.

    *title* is a message ID. *message* is one too, or text from outside, such as a
    provider's error: anyone can open these URLs, so it is always HTML-escaped.
    With *close_after* the tab closes itself after that many seconds.
    """
    texts = page_texts(language)
    heading = escape(texts[title])
    color = "#22c55e" if ok else "#ef4444"
    script = (
        f"<script>setTimeout(()=>window.close(),{close_after * 1000})</script>"
        if close_after
        else ""
    )
    return (
        "<!DOCTYPE html>"
        f'<html lang="{LANGUAGES[language]}" dir="{direction(language)}">'
        f'<head><meta charset="utf-8"><title>{heading}</title></head>'
        '<body style="font-family:system-ui;text-align:center;padding:60px">'
        f'<h2 style="color:{color}">{heading}</h2>'
        f'<p dir="auto">{escape(texts.get(message, message))}</p>'
        f"{script}</body></html>"
    )


__all__ = [
    "LANGUAGES",
    "direction",
    "page_texts",
    "preferred_language",
    "result_page",
]
