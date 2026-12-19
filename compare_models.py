"""Read the same invoices with other local models, to see which is most accurate.

Results go to results-<model>/. Then: python evaluate.py --results results-<model>"""
import extract

MODELS = ["gemma3:4b"]

if __name__ == "__main__":
    for m in MODELS:
        extract.main(["--model", m, "--out", str(extract.HERE / ("results-" + m.replace(":", "-")))])
