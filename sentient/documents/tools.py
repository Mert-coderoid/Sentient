"""The chat's hands on the user's documents. Looking, tying and planning change no file. Moving files and taking that back each
ask the user first, with the list they agree to."""

from __future__ import annotations

from datetime import date
from typing import Any

from sentient.documents import details
from sentient.documents.links import KINDS
from sentient.documents.moves import Refused
from sentient.signals.texts import say
from sentient.tools.base import Risk, ToolContext, ToolPlugin, tool

NOT_ASKED = {"error": "Only the user's own question in a chat may look through their documents."}
GONE = {"error": "There is no document with that id. Take the id from documents_list or find_everywhere."}
_LIST = ("id", "name", "type", "sender", "recipient", "product", "day", "amount", "deadline", "task", "warranty_until", "invoice_number", "path", "state")


def _docs(ctx: ToolContext) -> Any:
    service = getattr((ctx.extra or {}).get("app"), "documents", None) if ctx.origin == "user" and ctx.channel != "mcp" else None
    return service if service is not None and service.cfg.enabled else None


@tool("documents_list", risk=Risk.read, untrusted_output=True)
async def documents_list(ctx: ToolContext, type: str = "", about: str = "", words: str = "", since: str = "", until: str = "", due_until: str = "", warranty_until: str = "",
                         folder: str = "", copies: bool = False, collection: str = "", limit: int = 20) -> dict:
    """List the user's own files (bills, warranties, contracts, letters, manuals, tickets ...) by what is known about them. `type`:
    statement, payslip, reminder, warranty, cancellation, offer, delivery_note, order, invoice, insurance, tax, contract, ticket,
    medical, certificate, cv, manual, official, letter, other. `about`: a person, company, product or project. `words`: what stands in the
    text, in its language. `since`/`until`: the document's day. `due_until`, `warranty_until`: what ends between today and that
    day, soonest first. All days YYYY-MM-DD. `copies`: only files that lie in several places. `collection`: a saved list. An
    empty field means it isn't known, not that there is none. Read one with documents_show before you state details."""
    docs = _docs(ctx)
    if docs is None:
        return NOT_ASKED
    wanted = {"type": type, "about": about, "words": words, "since": since, "until": until, "due_until": due_until, "warranty_until": warranty_until, "folder": folder, "copies": copies}
    if collection:
        saved = next((c for c in await docs.collections() if c["name"].casefold() == collection.strip().casefold()), None)
        if saved is None:
            return {"error": "There is no collection with that name.", "collections": [c["name"] for c in await docs.collections()]}
        wanted = saved["wanted"] | {k: v for k, v in wanted.items() if v}
    if wanted["type"] and wanted["type"] not in details.TYPES:
        return {"error": f"`type` is one of {', '.join(details.TYPES)}."}
    try:
        for name in ("since", "until", "due_until", "warranty_until"):
            if wanted.get(name):
                date.fromisoformat(wanted[name])
    except ValueError:
        return {"error": "Days must be written like 2027-01-31."}
    found, held = await docs.listed(**wanted, limit=max(1, min(int(limit), 50))), await docs.held("to_claude")
    kept, found["documents"] = sum(d["id"] in held for d in found["documents"]), [d for d in found["documents"] if d["id"] not in held]
    shown = [{k: v for k in _LIST if (v := d.get(k)) and not (k == "state" and v == "read")} | ({"places": d["places"]} if d["places"] > 1 else {}) for d in found["documents"]]
    return {"of": found["of"], "documents": shown, "not_read_closely_yet": await docs.waiting(), **({"kept_back_by_the_users_rules": kept} if kept else {}), **await docs.not_all_there()}


@tool("documents_show", risk=Risk.read, untrusted_output=True)
async def documents_show(ctx: ToolContext, id: str, near: str = "", offset: int = 0) -> dict:
    """Show one document to the user (the chat puts a button to open it under this call) and read it: its text, what is known about
    it with the words that prove it, where it lies and lay, its versions, and what it is tied to. `near`: words to start at;
    `offset`: go on from `next_offset`. The text of identity papers and password files is never given to you, but the user can
    still open them."""
    docs = _docs(ctx)
    if docs is None:
        return NOT_ASKED
    one = await docs.one(id.strip())
    if one is None:
        return GONE
    held = await docs.held("to_claude")
    if one["id"] in held:
        return {"document": {"id": one["id"], "name": "Kept on this computer"} if one["places"] else None, "kept_back": "The user's rules keep this file on their computer. They can open it with the button."}
    one["links"] = [link for link in one["links"] if link["to"].removeprefix("document:") not in held]
    text, part = await docs.text(one["id"]), max(2000, (ctx.result_limit or 12000) - 4000)
    start = max(0, int(offset))
    if near.strip() and not start:
        low = text.lower()
        start = max(0, min((i for w in near.lower().split() if (i := low.find(w)) >= 0), default=0) - 300)
    out = {**one, "document": {"id": one["id"], "name": one["name"]} if one["places"] else None, "text": text[start:start + part], "characters": len(text)}
    if not one["places"]:
        out["gone"] = "The file isn't in the folders any more."
    if start + part < len(text):
        out["next_offset"] = start + part
    return out


async def _links(docs: Any, doc: str) -> list[dict]:
    held = await docs.held("to_claude")
    return [link for link in await docs.links.of(f"document:{doc}") if link["to"].removeprefix("document:") not in held]


@tool("documents_tie", risk=Risk.write, internal=True)
async def documents_tie(ctx: ToolContext, id: str, to: str, name: str = "", relation: str = "about") -> dict:
    """Tie a document to what it belongs to, when the user says so. `to`: person, organisation, product, project, place or event with
    its `name`; or the whole name of a node from documents_show or open_duties, like "duty:<key>" or "document:<id>". Changes no file."""
    docs = _docs(ctx)
    if docs is None:
        return NOT_ASKED
    if await docs.one(id.strip()) is None:
        return GONE
    to = to.strip()
    if to == "project":
        node = f"project:{docs.app.worklog.projects().named(name) or name.strip()}" if name.strip() else ""
    elif to in KINDS:
        node = f"thing:{await docs.links.thing(to, name, 'user')}" if name.strip() else ""
    else:
        node = to if to.partition(":")[0] in ("duty", "document") and await docs.links.there(to) else ""
    if not node:
        return {"error": "I don't know that. Give `to` and `name`, or a node that exists."}
    made = await docs.links.tie(f"document:{id.strip()}", node, relation.strip()[:40] or "about", "user", "the user said so")
    return {"tied": made, "already_there": not made, "links": await _links(docs, id.strip())}


@tool("documents_correct", risk=Risk.write, internal=True)
async def documents_correct(ctx: ToolContext, id: str = "", field: str = "", value: str = "", untie: int = 0, agree: int = 0) -> dict:
    """Put right what is known, when the user says so. `field` and `value` of document `id`: type, sender, recipient, product, day, amount, deadline,
    task or warranty_until; an empty value takes it away. `untie`: the number of a link that is wrong. `agree`: the number of a
    suggested link ("maybe") that is right. What was there stays in the history."""
    docs = _docs(ctx)
    if docs is None:
        return NOT_ASKED
    if untie or agree:
        return {"done": await (docs.links.untie(int(untie)) if untie else docs.links.agree(int(agree)))}
    try:
        done = await docs.set_field(id.strip(), field.strip(), value)
    except ValueError:
        return {"error": "Days must be written like 2027-01-31."}
    return {"done": True} if done else {"error": "I don't know that document, field or type."}


@tool("documents_collection", risk=Risk.write, internal=True)
async def documents_collection(ctx: ToolContext, name: str, type: str = "", about: str = "", words: str = "", folder: str = "", since: str = "", until: str = "", remove: bool = False) -> dict:
    """Keep a wish as a collection ("Steuer 2026"): new documents that fit are in it by themselves, and no file moves. `remove` forgets the
    collection, never a file."""
    docs = _docs(ctx)
    if docs is None:
        return NOT_ASKED
    if not name.strip():
        return {"error": "A collection needs a name."}
    if remove:
        return {"removed": await docs.drop_collection(name.strip())}
    wanted = {k: v for k, v in {"type": type, "about": about, "words": words, "folder": folder, "since": since, "until": until}.items() if v}
    if not wanted or (type and type not in details.TYPES):
        return {"error": f"Say what belongs in it. `type` is one of {', '.join(details.TYPES)}."}
    await docs.save_collection(name, wanted)
    return {"saved": name.strip(), "holds_now": (await docs.listed(**wanted, limit=1))["of"]}


async def _told(docs: Any, plan: dict, most: int = 40) -> dict:
    """A list as a model may see it: without the names of files the user's rules keep here."""
    held, moves = await docs.held("to_claude"), plan.get("moves", [])
    shown = [m for m in moves if m["document"] not in held]
    return plan | {"moves": shown[:most]} | ({"kept_back_by_the_users_rules": len(moves) - len(shown)} if len(shown) < len(moves) else {})


@tool("documents_plan", risk=Risk.write, internal=True)
async def documents_plan(ctx: ToolContext, title: str = "", folder: str = "", scheme: str = "", files: list[dict] | None = None, earlier: bool = False) -> dict:
    """Make a list of moves and new names for the user to look at. No file is touched. Either a whole `folder` with a `scheme`: type_year
    (kind/year), sender (sender/year), year (year/kind), names (only better names); or `files`: [{"doc": id, "folder": "Rechnungen/2026",
    "name": "new name"}], each part optional. With `earlier` alone: the lists made lately, also by a task, with what was moved and the `plan` to
    take one back with documents_carry_out; look there when the user wants files back. Show the user the list and what was left out, then ask whether to carry it out."""
    docs = _docs(ctx)
    if docs is None:
        return NOT_ASKED
    if earlier:
        return {"lists": [await _told(docs, p, 5) for p in await docs.moves.recent()]}
    language = docs.app.config.assistant.language
    try:
        if files:
            return await _told(docs, await docs.moves.plan(title, [f for f in files if isinstance(f, dict)]))
        return await _told(docs, await docs.moves.by_scheme(folder, scheme or "type_year", {t: say(language, f"document_type_{t}") for t in details.TYPES}))
    except Refused as exc:
        return {"error": str(exc)}


async def _what(args: dict, ctx: ToolContext) -> dict:
    """The card names the list, so that the yes is for exactly these files."""
    docs = _docs(ctx)
    try:
        p = await docs.moves.show(str(args.get("plan") or ""), 3) if docs else {}
    except Refused:
        p = {}
    label = "Puts files back" if args.get("take_back") else "Moves and renames files"
    return {"risk_label": label, "target": f"{p['title']} ({p['files']}): " + "; ".join(f"{m['from']} → {m['to']}" for m in p["moves"])} if p else {"risk_label": label}


@tool("documents_carry_out", risk=Risk.write, describe_fn=_what, allow_for_chat=False)
async def documents_carry_out(ctx: ToolContext, plan: str, take_back: bool = False) -> dict:
    """Carry out a list from documents_plan, or with `take_back` undo it. Call it only after the user said yes to that list; they are asked
    once more. Nothing is ever overwritten or deleted; a file that changed since stays where it is. Say how many failed and why."""
    docs = _docs(ctx)
    if docs is None:
        return NOT_ASKED
    try:
        return await _told(docs, await (docs.moves.take_back(plan) if take_back else docs.moves.carry_out(plan)))
    except Refused as exc:
        return {"error": str(exc)}


class DocumentsPlugin(ToolPlugin):
    id = "documents"
    display_name = "Your documents"
    description = "Your bills, contracts, warranties, letters and other files: find, show and tie together."
    category = "core"
    icon = "IconFolder"
    selection_hint = "document, file, bill, invoice, warranty, contract, letter, manual, duplicate, belge, dosya, fatura, garanti, sözleşme, Rechnung, Vertrag, Garantie, Unterlagen"
    tools = [documents_list, documents_show, documents_tie, documents_correct, documents_collection]


class TidyPlugin(ToolPlugin):
    """Apart from the others: a request to tidy up needs exactly these two, and no other request does."""

    id = "documents_order"
    display_name = "Files in order"
    description = "Put folders in order: propose where files go and what they are called, carry it out after a yes, and take it back."
    category = "core"
    icon = "IconFolder"
    selection_hint = ("tidy up, organise, sort, move, rename, downloads folder, folder structure, klasör, indirilenler, düzenle, düzenlemek, taşı, yeniden adlandır, "
                      "öneri, undo, take back, put files back, geri al, geri koy, eski yerine, rückgängig, aufräumen, ordnen, sortieren, verschieben, umbenennen, Ordner")
    tools = [documents_plan, documents_carry_out]
