"""JSON shapes Claude must return (structured outputs). Every object is closed and fully required."""

from __future__ import annotations


def _obj(**props) -> dict:
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}


def _list(item) -> dict:
    return {"type": "array", "items": item}


_STR = {"type": "string"}
_POINT = _obj(text=_STR, ref=_STR)

SUMMARY = _obj(
    title=_STR,
    tldr=_STR,
    sections=_list(_obj(heading=_STR, points=_list(_POINT))),
    definitions=_list(_obj(term=_STR, definition=_STR, ref=_STR)),
    steps=_list(_POINT),
    examples=_list(_POINT),
    warnings=_list(_POINT),
    takeaways=_list(_STR),
    review_questions=_list(_obj(question=_STR, answer=_STR)),
    flashcards=_list(_obj(front=_STR, back=_STR)),
    next_actions=_list(_STR),
    open_questions=_list(_STR),
    diagrams=_list(_obj(image=_STR, ref=_STR, caption=_STR, after_section=_STR)),
    tags=_list(_STR),
    links=_list(_STR),
)

VERIFICATION = _obj(
    summary=SUMMARY,
    added_points=_list(_STR),
    removed_statements=_list(_STR),
    unclear=_list(_STR),
)

ROUTE = _obj(
    options=_list(_obj(
        action={"type": "string", "enum": ["append", "new"]},
        note=_STR,
        folder=_STR,
        title=_STR,
        score={"type": "integer"},
        reason=_STR,
    )),
    links=_list(_STR),
    tags=_list(_STR),
)
