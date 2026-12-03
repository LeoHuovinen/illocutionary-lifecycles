"""Export of stored sessions into three outside formats, the message list of OpenAI and Hugging Face chat data, a
ConvoKit corpus and an IETF vCon, read from storage without starting a session.

This repository runs conversations through authored illocutionary states (named for speech act theory, where an
utterance's force is what it does, such as asking or answering), with analyzers (separate calls with their own prompts
over the latest utterance), not the reply itself, updating the pragmatic state (what the dialogue has established so
far, from which the next prompt is composed), and its record, kept by the folder ``memory``, is what a researcher
takes out of the package to study or train on. This module, in the folder ``server`` beside the card readers, is a
helper and not an adapter, because it never runs beside a live conversation. It reads a finished session through the
reading-only storage vendors of ``illocutionary_lifecycles.memory.persistence.ReadOnlySaveLoad``, so it can write
nothing, needs no model key and loads no flow.

The work has three steps. ``streams_from_store`` reads one session's stored events and groups them by category, the
same grouping ``illocutionary_lifecycles.memory.memory.ReadCache.build`` makes, and a live session's streams from
``illocutionary_lifecycles.server.adapter_callback_handlers.EventStreamReader.event_streams`` serve equally.
``turn_rows`` turns the streams into one plain dict per utterance, the one shape every format is written from, with
the session id, the position, the role, the text, whether it was cut short, the time it was recorded, the state it was
said in, the analyzer results over it, the prompt a reply was composed from and the utterance it answers. The three
writers ``to_messages``, ``to_convokit`` and ``to_vcon`` each select, rename and group those fields, so a new format is
one more writer over the same rows.

Two values are approximate, as the record does not hold them exactly. ``reply_to`` is the previous utterance of the
other role, since the record does not store which user line a reply answers, and ``recorded_at`` is the time the event
was created, missing for sessions stored before that field was added.

Run it from the command line with ``python -m
illocutionary_lifecycles.server.adapter_callback_handlers.ConversationExport``, naming the vendor ("local" or
"cosmos"), the address (a directory, or the container prefix for Cosmos DB), the format, the output path and either
one session id or, for "local", every session of the directory.
"""
from __future__ import annotations

import argparse
import json
import os
import uuid
from typing import Any

from illocutionary_lifecycles.memory.persistence.PersistentSaveLoadBase import build_persistent_connection
from illocutionary_lifecycles.server.adapter_callback_handlers.AdapterCallbackHandlerHelpers import merged_events

_UTTERANCE_CATEGORIES = ("UtteranceEvent", "InterruptedUtteranceEvent")


def streams_from_store(StorageVendorName: str, StorageVendorAddress: Any, SessionConversationId: str) -> dict:
    """Return the stored events of ``SessionConversationId`` as a dict from category to a list of event dicts sorted by
    refresh index, read through the reading-only twin of ``StorageVendorName`` at ``StorageVendorAddress``, as the
    module docstring above explains."""
    name = StorageVendorName if StorageVendorName.endswith("-readonly") else f"{StorageVendorName}-readonly"
    store = build_persistent_connection(name, StorageVendorAddress)
    streams: dict[str, list[dict[str, Any]]] = {}
    for EventDict in store.read_persistent_batch(SessionConversationId):
        streams.setdefault(EventDict.get("CATEGORY"), []).append(EventDict)
    for events in streams.values():
        events.sort(key=lambda e: e.get("event_refresh_idx", -1))
    return streams


def local_session_ids(Directory: str) -> list[str]:
    """Return the ids of every session the "local" vendor has stored in ``Directory``, the names of its folders that
    hold a folder events, sorted."""
    if not os.path.isdir(Directory):
        return []
    return sorted(n for n in os.listdir(Directory) if os.path.isdir(os.path.join(Directory, n, "events")))


def turn_rows(streams: dict, SessionConversationId: str) -> list[dict[str, Any]]:
    """Return one dict per recorded utterance of ``streams``, in order, with the keys ``conversation_id``, ``idx``,
    ``role``, ``text``, ``truncated``, ``heard``, ``recorded_at``, ``state``, ``analyzers``, ``prompt`` and
    ``reply_to``, as the module docstring above explains."""
    prompts = {e.get("event_refresh_idx"): e for e in streams.get("ComposedPromptEvent", [])}
    rows: list[dict[str, Any]] = []
    state = None
    last_by_role: dict[str, int] = {}
    for RefreshIndex, EventCategory, EventDict in merged_events(streams):
        if EventCategory == "ConversationStateEvent":
            state = EventDict.get("conversation_state")
        elif EventCategory == "ComposedPromptEvent" and state is None:
            state = EventDict.get("source_state_idx")
        elif EventCategory == "AnalyzerEvent":
            target = EventDict.get("analyzed_utterance_idx")
            for row in reversed(rows):
                if row["idx"] == target:
                    row["analyzers"].append({"type": EventDict.get("PragmaticAnalyzerType"),
                                             "instance": EventDict.get("PragmaticAnalyzerInstance"),
                                             "results": EventDict.get("results", {})})
                    break
        elif EventCategory in _UTTERANCE_CATEGORIES:
            role = EventDict.get("role", "")
            source = prompts.get(EventDict.get("source_refresh_idx", -1))
            other = "assistant" if role == "user" else "user"
            rows.append({
                "conversation_id": SessionConversationId,
                "idx": RefreshIndex,
                "role": role,
                "text": EventDict.get("transcription", ""),
                "truncated": bool(EventDict.get("truncated")) or EventCategory == "InterruptedUtteranceEvent",
                "heard": EventDict.get("heard"),
                "recorded_at": EventDict.get("recorded_at"),
                "state": state,
                "analyzers": [],
                "prompt": (source or {}).get("prompt"),
                "reply_to": last_by_role.get(other),
            })
            last_by_role[role] = RefreshIndex
    return rows


def to_messages(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Return the session of ``rows`` as one record of the role and content message list that OpenAI fine-tuning and
    Hugging Face chat datasets read, with the prompt of each reply as a system message before it when it changed."""
    messages: list[dict[str, str]] = []
    last_prompt = None
    for row in rows:
        if row["role"] == "assistant" and row["prompt"] and row["prompt"] != last_prompt:
            messages.append({"role": "system", "content": row["prompt"]})
            last_prompt = row["prompt"]
        messages.append({"role": row["role"], "content": row["text"]})
    return {"messages": messages}


def to_convokit(sessions: dict[str, list[dict[str, Any]]], OutputDirectory: str) -> None:
    """Write the sessions of ``sessions``, a dict from session id to its rows, as one ConvoKit corpus in
    ``OutputDirectory``, the five files ``utterances.jsonl``, ``speakers.json``, ``conversations.json``, ``corpus.json``
    and ``index.json`` that ``convokit.Corpus(filename=OutputDirectory)`` loads."""
    os.makedirs(OutputDirectory, exist_ok=True)
    speakers: dict[str, dict] = {}
    conversations: dict[str, dict] = {}
    with open(os.path.join(OutputDirectory, "utterances.jsonl"), "w", encoding="utf-8") as fh:
        for SessionConversationId, rows in sessions.items():
            conversations[SessionConversationId] = {}
            root = None
            for row in rows:
                uid = f"{SessionConversationId}:{row['idx']}"
                root = root or uid
                speaker = f"{SessionConversationId}:{row['role']}" if row["role"] == "user" else "assistant"
                speakers.setdefault(speaker, {"role": row["role"]})
                fh.write(json.dumps({
                    "id": uid, "speaker": speaker, "conversation_id": root,
                    "reply_to": None if row["reply_to"] is None else f"{SessionConversationId}:{row['reply_to']}",
                    "timestamp": row["recorded_at"], "text": row["text"],
                    "meta": {"role": row["role"], "state": row["state"], "truncated": row["truncated"],
                             "heard": row["heard"], "analyzers": row["analyzers"], "prompt": row["prompt"],
                             "il_session_id": SessionConversationId},
                }, ensure_ascii=False) + "\n")
            if root:
                conversations[root] = conversations.pop(SessionConversationId)
                conversations[root]["il_session_id"] = SessionConversationId
            else:
                conversations.pop(SessionConversationId)
    utterance_meta = {"role": ["<class 'str'>"], "state": ["<class 'int'>"], "truncated": ["<class 'bool'>"],
                      "heard": ["<class 'str'>"], "analyzers": ["<class 'list'>"], "prompt": ["<class 'str'>"],
                      "il_session_id": ["<class 'str'>"]}
    files = {
        "speakers.json": speakers,
        "conversations.json": conversations,
        "corpus.json": {"source": "illocutionary-lifecycles"},
        "index.json": {"utterances-index": utterance_meta, "speakers-index": {"role": ["<class 'str'>"]},
                       "conversations-index": {"il_session_id": ["<class 'str'>"]},
                       "overall-index": {"source": ["<class 'str'>"]}, "version": 1, "vectors": []},
    }
    for name, value in files.items():
        with open(os.path.join(OutputDirectory, name), "w", encoding="utf-8") as fh:
            json.dump(value, fh, ensure_ascii=False)


def to_vcon(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Return the session of ``rows`` as one vCon object of the IETF draft draft-ietf-vcon-vcon-core-04, with the user
    and the assistant as ``parties``, every utterance as a text ``dialog`` entry, and the state, analyzer results and
    composed prompt of each utterance as ``analysis`` entries pointing at it."""
    SessionConversationId = rows[0]["conversation_id"] if rows else ""
    roles = ["user", "assistant"]
    dialog: list[dict[str, Any]] = []
    analysis: list[dict[str, Any]] = []
    for row in rows:
        speaker = roles.index(row["role"]) if row["role"] in roles else 0
        dialog.append({"type": "text", "start": row["recorded_at"], "duration": 0,
                       "parties": [speaker, 1 - speaker], "mediatype": "text/plain",
                       "encoding": "none", "body": row["text"]})
        body = {"state": row["state"], "truncated": row["truncated"], "heard": row["heard"],
                "analyzers": row["analyzers"], "prompt": row["prompt"], "reply_to_dialog":
                next((i for i, r in enumerate(rows) if r["idx"] == row["reply_to"]), None)}
        analysis.append({"type": "illocutionary-lifecycles-turn", "dialog": len(dialog) - 1,
                         "mediatype": "application/json", "vendor": "illocutionary-lifecycles",
                         "schema": "turn-row-1", "encoding": "json", "body": body})
    return {
        "vcon": "0.4.0",
        "uuid": str(uuid.uuid5(uuid.NAMESPACE_URL, f"illocutionary-lifecycles:{SessionConversationId}")),
        "created_at": rows[0]["recorded_at"] if rows else None,
        "subject": f"illocutionary-lifecycles session {SessionConversationId}",
        "parties": [{"name": "user", "role": "customer"}, {"name": "assistant", "role": "agent"}],
        "dialog": dialog, "analysis": analysis, "attachments": [],
    }


def export(StorageVendorName: str, StorageVendorAddress: Any, SessionConversationIds: list[str],
           Format: str, OutputPath: str) -> int:
    """Export every session of ``SessionConversationIds`` from the vendor ``StorageVendorName`` at
    ``StorageVendorAddress`` in ``Format`` ("messages", "convokit" or "vcon") to ``OutputPath``, a JSONL file for
    "messages" and a directory otherwise, and return the number of sessions written."""
    sessions = {sid: turn_rows(streams_from_store(StorageVendorName, StorageVendorAddress, sid), sid)
                for sid in SessionConversationIds}
    sessions = {sid: rows for sid, rows in sessions.items() if rows}
    if Format == "messages":
        os.makedirs(os.path.dirname(os.path.abspath(OutputPath)), exist_ok=True)
        with open(OutputPath, "w", encoding="utf-8") as fh:
            for rows in sessions.values():
                fh.write(json.dumps(to_messages(rows), ensure_ascii=False) + "\n")
    elif Format == "convokit":
        to_convokit(sessions, OutputPath)
    elif Format == "vcon":
        os.makedirs(OutputPath, exist_ok=True)
        for sid, rows in sessions.items():
            with open(os.path.join(OutputPath, f"{sid}.vcon.json"), "w", encoding="utf-8") as fh:
                json.dump(to_vcon(rows), fh, ensure_ascii=False, indent=2)
    else:
        raise ValueError(f"unknown format {Format!r}, expected messages, convokit or vcon")
    return len(sessions)


def main(argv: list[str] | None = None) -> None:
    """Parse the command line and run ``export``, as the module docstring above explains."""
    parser = argparse.ArgumentParser(description="Export stored sessions to messages JSONL, ConvoKit or vCon.")
    parser.add_argument("--vendor", required=True, choices=["local", "cosmos"])
    parser.add_argument("--address", required=True, help="directory for local, container prefix for cosmos")
    parser.add_argument("--session", action="append", default=[], help="session id, repeatable")
    parser.add_argument("--all", action="store_true", help="every session of the directory (local only)")
    parser.add_argument("--format", required=True, choices=["messages", "convokit", "vcon"])
    parser.add_argument("--out", required=True)
    args = parser.parse_args(argv)
    address: Any = args.address if args.vendor == "local" else {"prefix": args.address}
    ids = list(args.session)
    if args.all:
        if args.vendor != "local":
            parser.error("--all is supported for the local vendor only; name sessions with --session")
        ids += local_session_ids(args.address)
    if not ids:
        parser.error("name at least one --session, or --all for local")
    print(f"exported {export(args.vendor, address, ids, args.format, args.out)} session(s) to {args.out}")


if __name__ == "__main__":
    main()
