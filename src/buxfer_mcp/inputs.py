"""The types of the tools' arguments, so that an app's model sees numbers, lists and fixed choices in each tool's
schema, and the server refuses anything else.

The forms used before the types are still taken: a comma-separated string for a list, "" for an argument left out,
any case for a choice, and commas in a number. The tools then work on text: see number_text and joined."""
from typing import Annotated, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field


def about(kind, text):
    """An argument's type with its description, which apps show the model beside the argument. What the person or the
    agent must know before calling the tool belongs in the tool's own description instead."""
    return Annotated[kind, Field(description=text)]


class Strict(BaseModel):
    """An object inside an argument, such as a split piece. A key it doesn't have is refused, not dropped: a
    mistyped `tag` would otherwise leave the tags out without a word."""
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)


def choice(*values, default="", aliases=()):
    """One of values (or default, when left out), in any case; aliases maps other spellings to one of them."""
    known = {v.lower(): v for v in values}
    known.update(dict(aliases))
    allowed = values if default is None else tuple(dict.fromkeys((default, *values)))

    def normalise(v):
        if v is None:
            v = ""
        if not isinstance(v, str):
            return v
        v = v.strip().lower()
        return known.get(v, v) if v else default or ""

    return Annotated[Literal[allowed], BeforeValidator(normalise)]


def _number(v):
    if isinstance(v, bool):
        raise ValueError("Input should be a number")
    if isinstance(v, str):
        return v.replace(",", "").strip() or None
    return v


Finite = Annotated[float, Field(allow_inf_nan=False)]
Number = Annotated[Finite, BeforeValidator(_number)]
OptionalNumber = Annotated[Finite | None, BeforeValidator(_number)]


def whole(default):
    """A whole number with a default, which "" and null also give."""
    return Annotated[int, BeforeValidator(lambda v: default if v is None or v == "" else v)]


def number_text(value):
    """A number as the forms and filters take it: "" when left out, no ".0" on a whole one."""
    if value is None or isinstance(value, str):
        return value or ""
    return str(int(value)) if value == int(value) else str(value)


def _split(v):
    if v is None:
        return []
    if isinstance(v, str):
        return v.split(",") if v.strip() else []
    return v


def _names(v):
    """A string is split at its commas. An item of a list is one name or id: the tools join them with commas and
    split them again, so one that holds a comma would become two, and blank ones would clear a field."""
    if not isinstance(v, list):
        return [x for x in _split(v) if x.strip()] if v is None or isinstance(v, str) else v
    items = [str(x) if type(x) is int else x for x in v]  # ids may come as numbers
    if any(isinstance(x, str) and ("," in x or not x.strip()) for x in items):
        raise ValueError("A list item can't be blank or hold a comma: give each name or id as its own item")
    return items


Names = Annotated[list[str], BeforeValidator(_names)]


def joined(value):
    """A list argument as comma-separated text. Tag names can't hold a comma, nor can ids."""
    return value if isinstance(value, str) else ",".join(value or ())


# --- the choices ---

STATUSES = ("cleared", "pending", "reconciled")
Status = choice(*STATUSES)

# Every type in Buxfer's API help, to filter a list by
ListType = choice("expense", "income", "refund", "transfer", "payment", "investment_buy", "investment_sell",
                  "investment_dividend", "reinvestment", "capital_gain", "capital_loss", "sharedBill",
                  "paidForFriend", "settlement", "loan")
CountType = choice("expense", "income", "refund", "transfer")  # what Buxfer can count by
SaveType = choice("expense", "income", "refund", "transfer")   # what this server can write
PieceType = choice("expense", "income", "refund")

_TEXT_MATCHES = {"contains": "any", "contains_text": "any", "exact_match": "exact", "regexp": "wildcard"}
_AMOUNT_ALIASES = {"equal": "=", "gt": ">", "gte": ">=", "lt": "<", "lte": "<="}
_TEXT = ("any", "phrase", "exact", "starts_with", "wildcard")
_AMOUNTS = ("=", ">", ">=", "<", "<=")
TextMatch = choice(*_TEXT, aliases=_TEXT_MATCHES)
AmountMatch = choice(*_AMOUNTS, aliases=_AMOUNT_ALIASES)
RuleMatch = choice(*_TEXT, *_AMOUNTS, "!=",
                   aliases={**_TEXT_MATCHES, **_AMOUNT_ALIASES, "is": "=", "not_equal": "!=", "is not": "!="})
RuleField = choice("description", "amount", "date", "account", "transaction_type", default=None)
RuleActionKind = choice("tag_add", "description_edit", "description_remove", "type_edit", "status_edit",
                        "transfer_set_source", "transfer_set_destination", default=None)


def _yes_no(v):
    return None if isinstance(v, str) and not v.strip() else v


Period = choice("day", "week", "month", "year")
Every = Annotated[Annotated[int, Field(ge=1, le=31)] | None, BeforeValidator(lambda v: None if v == "" else v)]
YesNo = Annotated[bool | None, BeforeValidator(_yes_no)]  # None: left out
ApplyTo = choice("one_date", "this_and_future", default=None)
ApplyToChange = choice("one_date", "this_and_future")  # "": left out, for a new repeat

BudgetPeriod = choice("week", "two_weeks", "month", "year", "once")  # "": left out, for a change
BudgetType = choice("expense", "income")
ApplyToBudgetChange = choice("one_period", "this_and_future")  # "": left out, for a new budget
ApplyToBudget = choice("one_period", "this_and_future", "whole_budget", default=None)

UploadType = choice("auto", "ofx", "qfx", "csv", "qif", "iif", "json", default="auto")

FileFormat = choice("csv", "ofx", "qif", default="csv")

COLUMNS = ("date", "description", "amount", "tags", "debit", "credit", "balance", "type", "memo", "ignore")


def _column(v):
    return (v.strip().lower() or "ignore") if isinstance(v, str) else v


Columns = Annotated[list[Annotated[Literal[COLUMNS], BeforeValidator(_column)]], BeforeValidator(_split)]


# --- arguments that several tools share ---

Start = about(int, "The first record wanted. A long list is cut, and the answer then gives the next one")
Month = about(str, "Instead of start_date and end_date, e.g. 'jan 2024'")
