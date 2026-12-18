# Forms in other languages

If the application form is in Spanish, French, German, Italian, Portuguese, Dutch or any language your model knows, the agent still fills it from your English profile and picks options in the form's own language. No setup is needed; it's on by default.

```
  🌐 this form is in Spanish – I'll read it in English and fill it in Spanish
  ✎ 'País de residencia *' ← 'Reino Unido' [profile]
  ✎ '¿Necesitarás patrocinio de visa…' ← 'No' [profile]
  ✎ 'Años de experiencia *' ← 'Más de 5 años' [llm]
```

## Why the page isn't translated in the browser

Chrome's "Translate this page" rewrites the text inside the form. Many application forms (React, Workday, Greenhouse) then break: dropdowns show translated names the site no longer accepts, validation messages change, and sometimes the submit fails. The agent therefore leaves the page untouched and translates in memory only.

## How it works

1. **Detect the language.** It reads the page's own words, because many sites declare `lang="en"` whatever the content.
2. **Translate the labels and options to English.** The common ones come from a built-in word list, so they need no model: Yes/No, First name, Email, Phone, Country, CV, cover letter, salary, notice period and similar. The rest go to your model in one batch. Translations are cached in `site_memory/translations.json`, so each label is translated once.
3. **Answer the English version** with your profile rules, saved answers and the model, exactly as on an English form.
4. **Pick the original option.** "United Kingdom" becomes the form's own "Reino Unido" option; "More than 5 years" becomes "Más de 5 años". For a dropdown whose options only load when you type, it types the page-language name first ("Reino Unido") and then the English one.
5. **Decide which button to press** (Next / Submit / Apply) and whether the submission worked (thank-you, job closed, already applied, field errors). Fixed word lists cover English, Spanish, French, German, Italian, Portuguese and Dutch, so these decisions never depend on a model.

## Questions it asks you

The question is shown in the form's language with the English underneath, e.g.:

```
❓ ¿Cuál es tu disponibilidad para viajar? *   (required)
   (English: What is your availability to travel? * · options: Nunca = Never; A veces = Sometimes)
```

Pick a number, or type the answer. Typed text is matched against the form's own options, so for a choice use the number or the form's wording.

## Settings

```yaml
translate:
  enabled: auto            # false = treat every form as English
  answer_language: english # or: page – the model's own text answers (motivation etc.) are translated into the form's language
```

`answer_language: english` is the default because English is the safest choice for an English CV. Use `page` when a job asks you to apply in its language.

## If the model is unavailable

The built-in word list still fills the standard fields (names, email, phone and so on). Anything it can't understand is asked of you or flagged. The pre-submit check never submits a form with required items still empty.

## Limits

- Labels are translated literally. A field the model mistranslates is answered like any other field, so check the review before submitting.
- The fixed button and confirmation words cover the six languages above. For others the agent relies on the model to find the buttons (the navigator) and on the page changing as evidence of submission.
- Right-to-left scripts (Arabic, Hebrew) haven't been tested.
