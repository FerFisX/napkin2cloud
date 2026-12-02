# Napkin2Cloud 🧻 → ☁️

**Snap a photo of your whiteboard or napkin architecture sketch. Get back a clean diagram, a Well-Architected review, a monthly cost range and a CloudFormation template that has already passed CloudFormation's own validator.**

Built in 60 minutes at the AWS re:Invent 2026 Builder Loft hackathon on **Amazon Bedrock**.

![sample napkin](static/sample-napkin.png)

## What it does and the problem it solves

Every system starts as boxes and arrows on a napkin or whiteboard. Turning that sketch into a real AWS design takes hours: pick services, redraw the diagram, think through security and reliability, guess the cost, then write the infrastructure code.

Napkin2Cloud does all of that from one photo:

1. **Reads your handwriting**, including messy labels, arrows, side notes like "users sign in w/ google" and "cheap!! < $50/mo".
2. **Maps every box to an AWS service** and fills in what the sketch implies but doesn't draw (the Google sign-in note becomes a Cognito + Google IdP component).
3. **Draws a clean architecture diagram**, colour-coded by layer.
4. **Runs a Well-Architected review**: risks by pillar and severity, each with a concrete fix.
5. **Estimates the monthly cost range** with its assumptions.
6. **Writes a CloudFormation template**, then **validates it with CloudFormation's `ValidateTemplate` API**. If the template is rejected, the error goes back to the model, which repairs the template, up to 2 times. You only see a template that CloudFormation has validated, or an honest "validation failed" badge.

## How it's built

```
photo ─► Flask ─► Amazon Bedrock Converse API (Claude Sonnet 4.6, vision)
                    │  forced tool use → strict JSON schema
                    ▼
          architecture JSON ─► Mermaid diagram (built server-side)
                    │
                    ▼
          CloudFormation ValidateTemplate ──fail──► Bedrock "repair" call ─┐
                    │ pass                                                  │
                    ▼  ◄────────────────────────────────────────────────────┘
                  browser UI
```

- **Amazon Bedrock, Converse API** with **Claude Sonnet 4.6** (`us.anthropic.claude-sonnet-4-6` cross-region inference profile). The image goes in as a native image content block.
- **Structured output via forced tool use**: `toolChoice` forces the model to call `emit_architecture`, whose JSON schema covers the components, connections, risks (with enums for pillar and severity), cost and template. There is no fragile JSON parsing of free text.
- **The diagram is built deterministically**: the model returns a graph and the server turns it into Mermaid. The model never writes diagram syntax, so the diagram always renders.
- **AWS CloudFormation `ValidateTemplate`** acts as a ground-truth checker in a generate → validate → repair loop.
- **Flask + vanilla JS + Mermaid** for the UI. The app is one Python file plus one HTML file.

## Run it

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
aws login            # or any credentials with bedrock:InvokeModel + cloudformation:ValidateTemplate
AWS_REGION=us-east-1 .venv/bin/python app.py
# open http://localhost:8080 and click "Try the sample napkin"
```

Optional: `MODEL_ID=<another Bedrock model or inference profile>` swaps the model.

## A reusable pattern

The core pattern works for any "LLM writes code" app: **vision → schema-forced tool call → validate against a real AWS API → feed the error back → repair**. Swap CloudFormation for `terraform validate`, `cfn-lint`, a SQL `EXPLAIN` or a unit test, and the same loop applies.

## What I learned and what's next

- **Learned:** forcing a tool call with a strict JSON schema made the output reliable enough to drive the whole UI. A real validator in the loop counts for more than prompt tweaking, because the model fixes its own mistakes when it gets the exact error.
- **Next:** a "Deploy" button that creates the stack with a change-set preview, live pricing from the AWS Price List API instead of a model estimate, and a mode that photographs an *existing* diagram and diffs it against what's deployed in your account.

## Screenshots

| Input sketch | Result | Validated + self-repaired CloudFormation |
|---|---|---|
| ![](screenshots/0-input-napkin.png) | ![](screenshots/1-results.jpg) | ![](screenshots/2-cloudformation-self-repair.jpg) |
