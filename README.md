# Invoice reader

Reads scanned invoices with a model on this computer (Ollama) and writes one JSON file per invoice. Nothing is sent to the internet.

## Use

1. Install once: `pip install -r requirements.txt` and `ollama pull qwen3-vl:8b-instruct`
2. Put PDF or image files in `invoices/`. Each PDF page counts as one invoice.
3. Run `python extract.py` (or press Run in PyCharm on `extract.py`).
4. Results are in `results/`, with a summary in `results/run.log`.

Expect 5 to 11 minutes per invoice on a laptop with a 4 GB graphics card. Settings are in `settings.py`.

Finished invoices are skipped. Use `--recheck` to apply the checks again without the model, `--redo` to read them again, and `--model` to try another local model.

## Reading the result

In the app, a person first confirms or corrects every doubtful field; only then is the JSON written. Readings that still wait are kept in the `a confirmer` subfolder, so closing the app loses nothing. After confirmation `manuscrit.verifie` is true and `a_verifier` is true only if a field was marked illegible. The command line (`extract.py`) writes the JSON directly, with the doubts listed in it.

The JSON is in French: `entete`, `lignes`, then what could not be trusted.

- `champs_incertains`: fields that could not be read with certainty, with what the model saw.
- `champs_absents`: fields the model did not find.
- `a_verifier` and `raisons_verification`: what a person should check.
- `lisibilite` of a line: `haute` when the lines add up to the total, `moyenne` when that could not be confirmed, `basse` when the line has a problem.
- `confiance_extraction`: `haute` when every check passed, `basse` when a main total is unreadable.
- `manuscrit`: the FN and PN numbers. Never verified automatically, so check them.

Each page is read twice. If the two readings of a field differ, it is marked unreadable.

## Limits

- An invoice that covers several pages becomes several results.
- Pages scanned upside down are not corrected; sideways pages are.
- A value that both readings get wrong in the same way is only caught if it breaks a sum.

## Measure accuracy

`python evaluate.py` compares `results/` with the correct values in `expected/`.
Tests: `pip install pytest`, then `python -m pytest`.
