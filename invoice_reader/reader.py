"""One page in, one invoice out."""
from PIL import Image

from . import images, model
from .combine import build

UPRIGHT = {"type": "object", "properties": {"upright": {"type": "string", "enum": ["first", "second"]}},
           "required": ["upright"]}


def make_upright(page, model_name):
    if not images.is_sideways(page):
        return page, 0
    turned = [page.transpose(Image.ROTATE_90), page.transpose(Image.ROTATE_270)]
    reply = model.ask(model_name, "Two copies of one page. In one the text is the right way up, in the "
                      "other it is upside down. Which is the right way up: first or second?",
                      [images.to_png(images.fit(t, 900)) for t in turned], UPRIGHT, 50)
    second = reply["upright"] == "second"
    return turned[second], 270 if second else 90


def read_page(page, source, number, model_name, default_currency="TND"):
    page, turned = make_upright(page, model_name)
    first = model.ask(model_name, model.RULES + model.FULL_EXTRA,
                      [images.to_png(images.fit(page, 1700))], model.FULL_SCHEMA)
    # Second, independent look: other size and contrast, header and totals only.
    second = model.ask(model_name, model.RULES,
                       [images.to_png(images.fit(images.clean(page), 2000))], model.SHORT_SCHEMA, 1500)
    closeup = read_closeup(page, model_name)
    raw = {"source": source, "page": number, "turned": turned, "first": first, "second": second,
           "closeup": closeup}
    return build(source, number, first, second, default_currency, turned=turned, closeup=closeup), raw


def read_closeup(page, model_name):
    """Third look, for what is easily missed: the small print and how it was paid."""
    w, h = page.size
    bottom = page.crop((0, int(h * 0.78), w, h))
    return model.ask(model_name, model.CLOSEUP,
                     [images.to_png(images.fit(page, 1400)), images.to_png(images.fit(bottom, 1900))],
                     model.CLOSEUP_SCHEMA, 400)
