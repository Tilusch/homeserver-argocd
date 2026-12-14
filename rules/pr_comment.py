#!/usr/bin/env python3
import argparse
import json
import os
import subprocess
import sys

AUTHOR = "github-actions[bot]"
LIMIT = 60000
MARKER = "<!-- rendered-diff -->"


def fit(text, limit=LIMIT):
    if len(text) <= limit:
        return text
    kept = text[:limit].rsplit("\n", 1)[0]
    fence = "\n```" if kept.count("```") % 2 else ""
    return f"{kept}{fence}\n\nCut off here. The summary of the workflow run has the rest.\n"


def body(text):
    return f"{MARKER}\n{fit(text)}"


def pages(text):
    decoder = json.JSONDecoder()
    position = 0
    while True:
        while position < len(text) and text[position].isspace():
            position += 1
        if position >= len(text):
            return
        page, position = decoder.raw_decode(text, position)
        yield from page


def own(comments):
    for comment in comments:
        if (comment.get("body") or "").startswith(MARKER) and (comment.get("user") or {}).get("login") == AUTHOR:
            return comment["id"]
    return None


def api(*arguments, text=None):
    return subprocess.run(["gh", "api", *arguments], input=text, capture_output=True, text=True, check=False)


def not_written(result):
    reason = (result.stderr or result.stdout or "no answer").strip().splitlines()[0]
    message = f"the rendered diff could not be written into the pull request ({reason}). The workflow needs the permission pull-requests: write. The summary of the run has the diff."
    if os.environ.get("GITHUB_ACTIONS") == "true":
        escaped = message.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
        print(f"::warning title=Rendered manifests::{escaped}")
    else:
        print(f"warning: {message}")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Writes the rendered diff into one comment on the pull request and updates that comment on later runs."
    )
    parser.add_argument("comment", help="file with the text of the comment")
    arguments = parser.parse_args(argv)
    event = os.environ.get("GITHUB_EVENT_PATH")
    if not os.path.isfile(arguments.comment) or not event or not os.path.isfile(event):
        return 0
    with open(event, encoding="utf-8") as source:
        request = (json.load(source) or {}).get("pull_request")
    if request is None:
        return 0
    with open(arguments.comment, encoding="utf-8") as source:
        payload = json.dumps({"body": body(source.read())})
    repository = os.environ["GITHUB_REPOSITORY"]
    listed = api("--paginate", f"repos/{repository}/issues/{request['number']}/comments?per_page=100")
    if listed.returncode != 0:
        return not_written(listed)
    identifier = own(pages(listed.stdout))
    if identifier is None:
        written = api("-X", "POST", f"repos/{repository}/issues/{request['number']}/comments", "--input", "-", text=payload)
    else:
        written = api("-X", "PATCH", f"repos/{repository}/issues/comments/{identifier}", "--input", "-", text=payload)
    if written.returncode != 0:
        return not_written(written)
    print("rendered diff: comment " + ("written" if identifier is None else "updated"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
