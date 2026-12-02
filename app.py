"""Napkin2Cloud: turn a hand-drawn architecture sketch into a reviewed, validated AWS stack.

One photo in -> Claude (vision) on Amazon Bedrock reads the sketch -> structured architecture
(forced tool use) -> clean diagram + Well-Architected review + cost range + CloudFormation,
which is checked by CloudFormation's own validator and auto-repaired by the model if it fails.
"""

import json
import os
import re
import time

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError
from flask import Flask, jsonify, request, send_from_directory

REGION = os.environ.get("AWS_REGION", "us-east-1")
MODEL_ID = os.environ.get("MODEL_ID", "us.anthropic.claude-sonnet-4-6")
MAX_REPAIRS = 2

cfg = Config(read_timeout=300, retries={"max_attempts": 3, "mode": "adaptive"})
bedrock = boto3.client("bedrock-runtime", region_name=REGION, config=cfg)
cfn = boto3.client("cloudformation", region_name=REGION)

app = Flask(__name__, static_folder="static")

SYSTEM = """You are a senior AWS solutions architect looking at a photo of a hand-drawn \
architecture sketch (napkin, whiteboard, notebook). Read every box, arrow and label, even messy \
handwriting. Map each element to the most fitting AWS service (serverless and managed first). \
If something is ambiguous, pick the most reasonable interpretation and say so in `assumptions`.
Then review it against the AWS Well-Architected pillars and write a CloudFormation YAML template \
that deploys the core of the design. The template must be valid CloudFormation: no placeholders \
that break parsing, use Parameters for anything account-specific, keep it under ~200 lines, and \
prefer resources that are cheap to deploy for a demo. Always call the emit_architecture tool."""

TOOL = {
    "toolSpec": {
        "name": "emit_architecture",
        "description": "Return the interpreted architecture, review, cost and CloudFormation.",
        "inputSchema": {
            "json": {
                "type": "object",
                "properties": {
                    "title": {"type": "string", "description": "Short name for the system"},
                    "summary": {"type": "string", "description": "2-3 sentences: what this system does"},
                    "what_i_read": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Literal labels/handwriting you read in the sketch",
                    },
                    "components": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "id": {"type": "string", "description": "short snake_case id"},
                                "label": {"type": "string", "description": "label as drawn"},
                                "aws_service": {"type": "string"},
                                "purpose": {"type": "string"},
                                "group": {
                                    "type": "string",
                                    "enum": ["client", "edge", "compute", "data", "integration", "ai", "security", "other"],
                                },
                            },
                            "required": ["id", "label", "aws_service", "purpose", "group"],
                        },
                    },
                    "connections": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "from": {"type": "string"},
                                "to": {"type": "string"},
                                "label": {"type": "string"},
                            },
                            "required": ["from", "to"],
                        },
                    },
                    "assumptions": {"type": "array", "items": {"type": "string"}},
                    "risks": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "pillar": {
                                    "type": "string",
                                    "enum": [
                                        "Operational Excellence",
                                        "Security",
                                        "Reliability",
                                        "Performance Efficiency",
                                        "Cost Optimization",
                                        "Sustainability",
                                    ],
                                },
                                "severity": {"type": "string", "enum": ["high", "medium", "low"]},
                                "issue": {"type": "string"},
                                "fix": {"type": "string"},
                            },
                            "required": ["pillar", "severity", "issue", "fix"],
                        },
                    },
                    "monthly_cost_usd": {
                        "type": "object",
                        "properties": {
                            "low": {"type": "number"},
                            "high": {"type": "number"},
                            "assumptions": {"type": "string"},
                        },
                        "required": ["low", "high", "assumptions"],
                    },
                    "cloudformation_yaml": {"type": "string"},
                },
                "required": [
                    "title", "summary", "what_i_read", "components", "connections",
                    "assumptions", "risks", "monthly_cost_usd", "cloudformation_yaml",
                ],
            }
        },
    }
}

FIX_TOOL = {
    "toolSpec": {
        "name": "emit_fixed_template",
        "description": "Return the corrected CloudFormation YAML.",
        "inputSchema": {
            "json": {
                "type": "object",
                "properties": {
                    "cloudformation_yaml": {"type": "string"},
                    "what_changed": {"type": "string", "description": "One short sentence"},
                },
                "required": ["cloudformation_yaml", "what_changed"],
            }
        },
    }
}


def call_tool(messages, tool, system=SYSTEM, max_tokens=12000):
    resp = bedrock.converse(
        modelId=MODEL_ID,
        system=[{"text": system}],
        messages=messages,
        inferenceConfig={"maxTokens": max_tokens, "temperature": 0.2},
        toolConfig={"tools": [tool], "toolChoice": {"tool": {"name": tool["toolSpec"]["name"]}}},
    )
    for block in resp["output"]["message"]["content"]:
        if "toolUse" in block:
            return block["toolUse"]["input"], resp["usage"]
    raise RuntimeError("Model did not return structured output")


def validate_template(body):
    try:
        cfn.validate_template(TemplateBody=body)
        return True, None
    except ClientError as e:
        return False, e.response["Error"]["Message"]


def to_mermaid(arch):
    shapes = {
        "client": ('(["', '"])'),
        "data": ('[("', '")]'),
        "integration": ('{{"', '"}}'),
        "edge": ('[/"', '"/]'),
    }
    lines = ["flowchart LR"]
    ids = {}
    for i, c in enumerate(arch.get("components", [])):
        nid = re.sub(r"[^A-Za-z0-9_]", "_", c["id"]) or f"n{i}"
        ids[c["id"]] = nid
        o, cl = shapes.get(c.get("group"), ('["', '"]'))
        text = f'{c["aws_service"]}<br/><small>{c["label"]}</small>'.replace('"', "'")
        lines.append(f"  {nid}{o}{text}{cl}")
        lines.append(f"  class {nid} g_{c.get('group', 'other')}")
    for conn in arch.get("connections", []):
        a, b = ids.get(conn["from"]), ids.get(conn["to"])
        if not a or not b:
            continue
        label = (conn.get("label") or "").replace('"', "'").replace("|", "/")
        lines.append(f'  {a} -->|"{label}"| {b}' if label else f"  {a} --> {b}")
    colors = {
        "client": "#e8eefc", "edge": "#efe7fb", "compute": "#fff1df", "data": "#e3f4ea",
        "integration": "#fde8ef", "ai": "#e6f6f8", "security": "#fdeaea", "other": "#f1f1f1",
    }
    for g, col in colors.items():
        lines.append(f"  classDef g_{g} fill:{col},stroke:#555,color:#111")
    return "\n".join(lines)


@app.get("/")
def index():
    return send_from_directory("static", "index.html")


@app.post("/api/analyze")
def analyze():
    f = request.files.get("image")
    if not f:
        return jsonify(error="Upload an image"), 400
    data = f.read()
    if len(data) > 3_750_000:
        return jsonify(error="Image too large (max ~3.7 MB)"), 400
    fmt = (f.mimetype or "image/png").split("/")[-1].replace("jpg", "jpeg")
    if fmt not in ("png", "jpeg", "gif", "webp"):
        return jsonify(error=f"Unsupported image type: {fmt}"), 400

    t0 = time.time()
    steps = []
    messages = [{
        "role": "user",
        "content": [
            {"image": {"format": fmt, "source": {"bytes": data}}},
            {"text": "Here is my architecture sketch. Turn it into a real AWS design."},
        ],
    }]
    try:
        arch, usage = call_tool(messages, TOOL)
        steps.append(f"Read sketch with {MODEL_ID} ({usage['inputTokens']} in / {usage['outputTokens']} out tokens)")

        template = arch.get("cloudformation_yaml", "")
        ok, err = validate_template(template)
        repairs = []
        attempt = 0
        while not ok and attempt < MAX_REPAIRS:
            attempt += 1
            steps.append(f"CloudFormation rejected template: {err} -> asking model to repair (try {attempt})")
            fixed, _ = call_tool(
                [{"role": "user", "content": [{"text": (
                    "This CloudFormation template failed `aws cloudformation validate-template` with:\n"
                    f"{err}\n\nFix it with the smallest change. Template:\n\n{template}"
                )}]}],
                FIX_TOOL,
                system="You fix CloudFormation templates. Return only valid YAML via the tool.",
                max_tokens=8000,
            )
            template = fixed["cloudformation_yaml"]
            repairs.append({"error": err, "change": fixed.get("what_changed", "")})
            ok, err = validate_template(template)
        arch["cloudformation_yaml"] = template
        steps.append("CloudFormation validate-template: PASSED" if ok else f"CloudFormation still invalid: {err}")
    except ClientError as e:
        return jsonify(error=e.response["Error"]["Message"]), 502
    except Exception as e:  # noqa: BLE001
        return jsonify(error=str(e)), 500

    return jsonify(
        architecture=arch,
        mermaid=to_mermaid(arch),
        validation={"valid": ok, "error": err, "repairs": repairs},
        steps=steps,
        model=MODEL_ID,
        seconds=round(time.time() - t0, 1),
    )


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8080"))
    print(f"Napkin2Cloud on http://localhost:{port}  (model {MODEL_ID}, region {REGION})")
    app.run(host="127.0.0.1", port=port, debug=False)
