"""Forms in other languages: detect the language, and the words the agent relies on in each.

Two layers:
  * this module – fixed word lists for the decisions that must never depend on a model: which button
    is Next / Submit / Apply, "thank you for applying", "job closed", "already applied", required markers,
    and Yes / No. Covers Spanish, French, German, Italian, Portuguese and Dutch.
  * translate.py – translates field labels and options to English (with the model, cached) so the profile
    rules and the model answer them like an English form; the original-language option is what gets picked.
"""
from __future__ import annotations

import re
from collections import Counter

SUPPORTED = ("en", "es", "fr", "de", "it", "pt", "nl")
NAMES = {"en": "English", "es": "Spanish", "fr": "French", "de": "German", "it": "Italian", "pt": "Portuguese",
         "nl": "Dutch", "pl": "Polish", "sv": "Swedish", "da": "Danish", "no": "Norwegian", "fi": "Finnish"}

# frequent short words – used to check what the page actually is (sites often declare lang="en" regardless)
STOPWORDS = {
    "en": "the and of to your you for with are this that please will have from be or is in on".split(),
    "es": "el la de que y en los las del por para con una su es se su usted tu tus al lo como".split(),
    "fr": "le la les de des et en du pour vous votre une est que dans sur au avec ce qui".split(),
    "de": "der die das und zu den ist nicht mit sie ihr ihre für von auf ein eine dem des im".split(),
    "it": "il la di che e per un una del della le gli sono con non si ai alla dei tuo suo".split(),
    "pt": "o a de que e do da em um uma para com não os as por seu sua você dos das no na".split(),
    "nl": "de het een en van te dat in is je u uw voor met op niet zijn aan bij als".split(),
}


def detect_language(declared: str, text: str) -> str:
    """Two-letter code. The page's own text decides when there's enough of it; otherwise the declared lang."""
    declared = (declared or "").lower().split("-")[0].split("_")[0]
    words = re.findall(r"[a-zà-ÿ]+", (text or "").lower()[:6000])
    if len(words) >= 40:
        counts = Counter(words)
        score = {lang: sum(counts[w] for w in sw) for lang, sw in STOPWORDS.items()}
        best, top = max(score.items(), key=lambda kv: kv[1])
        if top >= 8 and (best == declared or top >= 1.3 * score.get(declared, 0)):
            return best
    return declared if declared else "en"


# ---------------------------------------------------------------------------- words per decision
# (no leading ^ / trailing $ – each module wraps them as it needs)
NEXT_WORDS = (r"siguiente|continuar|guardar y continuar|suivant|continuer|enregistrer et continuer|weiter|"
              r"fortfahren|speichern und weiter|avanti|continua|prosegui|seguinte|próximo|proximo|avançar|"
              r"volgende|verder|doorgaan")
SUBMIT_WORDS = (r"enviar( (mi )?solicitud| candidatura)?|presentar solicitud|postularme|envoyer( ma candidature)?|"
                r"soumettre( ma candidature)?|postuler|absenden|bewerbung (absenden|senden)|senden|einreichen|"
                r"invia(re)?( candidatura)?|candidati|enviar candidatura|submeter|candidatar-me|verzenden|"
                r"verstuur|sollicitatie versturen|solliciteren")
HARD_SUBMIT_WORDS = (r"enviar solicitud|enviar candidatura|envoyer (ma )?candidature|soumettre|bewerbung absenden|"
                     r"absenden|invia candidatura|submeter|verzenden|sollicitatie versturen")
ENTRY_WORDS = (r"postular(se)?|aplicar( ahora)?|solicitar( empleo)?|inscribirse|postuler( maintenant)?|"
               r"candidater|jetzt bewerben|bewerben|candidati( ora)?|candidatar(-se)?|candidatura|"
               r"solliciteer( nu)?|nu solliciteren")
CONFIRM_WORDS = (r"gracias por (tu|su) (solicitud|candidatura|postulación|interés)|(tu|su) (solicitud|candidatura) "
                 r"(ha sido|fue) (enviada|recibida)|hemos recibido (tu|su) (solicitud|candidatura)|"
                 r"merci (pour|de) votre candidature|votre candidature a (bien )?été (envoyée|reçue|transmise)|"
                 r"nous avons (bien )?reçu votre candidature|vielen dank für ihre bewerbung|"
                 r"ihre bewerbung (wurde|ist) (erfolgreich )?(eingegangen|versendet|übermittelt|gesendet)|"
                 r"grazie per (la tua|la sua|aver inviato la) candidatura|la tua candidatura è stata (inviata|ricevuta)|"
                 r"obrigad[oa] pela sua candidatura|a sua candidatura foi (enviada|recebida)|"
                 r"bedankt voor (je|uw) sollicitatie|(je|uw) sollicitatie is (verzonden|ontvangen)")
CLOSED_WORDS = (r"la página que buscas no existe|esta (oferta|vacante|posición) (ya )?no está disponible|"
                r"oferta (cerrada|caducada|expirada)|ya no se aceptan (solicitudes|candidaturas)|"
                r"la page que vous recherchez n'existe pas|cette offre n'est plus disponible|offre (expirée|pourvue)|"
                r"diese (stelle|seite) (ist )?(nicht mehr verfügbar|existiert nicht)|stelle (wurde )?besetzt|"
                r"la pagina che stai cercando non esiste|questa (offerta|posizione) non è più disponibile|"
                r"esta (vaga|oferta) (já )?não está disponível|a página que procura não existe|"
                r"deze vacature is niet meer beschikbaar|de pagina die je zoekt bestaat niet")
DUPLICATE_WORDS = (r"ya (te has|se ha) postulado|ya has (enviado|presentado)|vous avez déjà postulé|"
                   r"sie haben sich bereits beworben|ti sei già candidato|você já se candidatou|"
                   r"je hebt al gesolliciteerd|u heeft al gesolliciteerd")
REQUIRED_WORDS = r"obligatorio|requerido|obligatoire|requis|erforderlich|pflichtfeld|obbligatorio|obrigatório|verplicht"
ERROR_WORDS = (r"es obligatorio|campo obligatorio|no es válido|est obligatoire|champ obligatoire|n'est pas valide|"
               r"ist erforderlich|pflichtfeld|ungültig|è obbligatorio|non è valido|é obrigatório|inválido|"
               r"is verplicht|ongeldig")

# Yes / No and a few option words every form has – usable with no model at all
GLOSSARY = {
    "sí": "Yes", "si": "Yes", "oui": "Yes", "ja": "Yes", "sim": "Yes", "no": "No", "non": "No", "nein": "No",
    "não": "No", "nao": "No", "nee": "No",
    "prefiero no decirlo": "Prefer not to say", "prefiero no responder": "Prefer not to say",
    "je préfère ne pas répondre": "Prefer not to say", "keine angabe": "Prefer not to say",
    "preferisco non rispondere": "Prefer not to say", "prefiro não dizer": "Prefer not to say",
    "zeg ik liever niet": "Prefer not to say",
    "hombre": "Male", "mujer": "Female", "homme": "Male", "femme": "Female", "männlich": "Male", "weiblich": "Female",
    "otro": "Other", "autre": "Other", "andere": "Other", "altro": "Other", "outro": "Other", "anders": "Other",
}
# the fields every form has, so they still fill when no model is reachable
LABELS = {
    "First name": "nombre|nombres|nombre de pila|prénom|prenom|vorname|nome|primeiro nome|voornaam",
    "Last name": "apellido|apellidos|nom de famille|nom|nachname|familienname|cognome|sobrenome|apelido|achternaam",
    "Full name": "nombre completo|nom complet|vollständiger name|nome completo|volledige naam",
    "Email": "correo|correo electrónico|email|e-mail|courriel|adresse e-mail|adresse email|e-mail-adresse|"
             "indirizzo email|e-mail adres|e-mailadres",
    "Phone": "teléfono|telefono|número de teléfono|téléphone|telephone|numéro de téléphone|telefon|telefonnummer|"
             "handynummer|telefone|número de telefone|telefoonnummer|mobiel nummer|móvil|portable",
    "City": "ciudad|ville|stadt|ort|città|citta|cidade|stad|plaats",
    "Country": "país|pais|pays|land|paese|nazione",
    "Postcode": "código postal|code postal|postleitzahl|plz|cap|codice postale|postcode",
    "Address": "dirección|direccion|adresse|anschrift|indirizzo|endereço|morada|adres",
    "LinkedIn profile": "perfil de linkedin|profil linkedin|linkedin-profil|profilo linkedin",
    "Resume/CV": "currículum|curriculum|currículum vitae|cv|lebenslauf|curriculum vitae|currículo",
    "Cover letter": "carta de presentación|carta de motivación|lettre de motivation|anschreiben|motivationsschreiben|"
                    "lettera di presentazione|carta de apresentação|motivatiebrief|sollicitatiebrief",
    "Salary expectation": "expectativa salarial|pretensión salarial|prétentions salariales|gehaltsvorstellung|"
                          "aspettativa salariale|pretensão salarial|salarisindicatie",
    "Notice period": "periodo de preaviso|préavis|kündigungsfrist|preavviso|aviso prévio|opzegtermijn",
}
_LABEL_INDEX = {alt.strip(): en for en, alts in LABELS.items() for alt in alts.split("|")}

YES_NO_TO = {
    "es": {"Yes": "Sí", "No": "No"}, "fr": {"Yes": "Oui", "No": "Non"}, "de": {"Yes": "Ja", "No": "Nein"},
    "it": {"Yes": "Sì", "No": "No"}, "pt": {"Yes": "Sim", "No": "Não"}, "nl": {"Yes": "Ja", "No": "Nee"},
}


def glossary_english(text: str) -> str | None:
    """English for a Yes/No-type option or a standard field label ("Nombre *" → "First name *")."""
    raw = (text or "").strip()
    key = raw.lower().rstrip(".:*✱ ").strip()
    if key in GLOSSARY:
        return GLOSSARY[key]
    if key in _LABEL_INDEX:
        return _LABEL_INDEX[key] + (" *" if raw.rstrip().endswith(("*", "✱")) else "")
    return None


def with_words(base: str, extra: str) -> str:
    """'(english|…)' + the other languages' words, as one alternation."""
    return f"(?:{base}|{extra})"
