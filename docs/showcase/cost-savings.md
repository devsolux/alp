---
title: Track Your Savings
description: See what running locally saves you, measured on your own machine
---

# 💸 Track Your Savings

ALP can record every inference call you make (the tokens, the latency, the energy) and work
out what the same calls would have cost on a cloud model. The numbers are computed and kept on
your machine; nothing is shared or uploaded.

## What you see

The **Cost Comparison** section of the web and desktop app's System panel shows, for the
current session:

- the tokens your local models processed;
- what those tokens would have cost on GPT-5.6 Sol, Claude Fable 5 and Gemini 3.1 Pro, at
  their list prices;
- the energy and FLOPs estimate behind each number.

Cloud models you route requests to are left out: only local inference counts as savings.

## How to set it up

Savings come from local telemetry, which is off by default. Turn it on and restart the server
(or the desktop app):

```bash
alp config set telemetry.enabled true
```

Then inspect the records yourself:

```bash
alp telemetry stats    # aggregated statistics
alp telemetry export   # every record
alp telemetry clear    # delete them
```

→ **[Telemetry & Traces](../user-guide/telemetry.md)**: what is measured and where it is stored.

→ **[Privacy](../telemetry.md)**: what ALP keeps on your machine and what connects out.
