# Synthetic demo walkthrough

This walkthrough shows the UI and API behavior with synthetic providers. It
does not use a personal profile or live financial data.

## Start the demo

From the repository root, start the UI:

```sh
just demo
```

Open the loopback address printed by Streamlit. The demo launcher binds to
`127.0.0.1`, installs synthetic providers, disables dotenv loading and blocks
non-loopback network access.

To start the synthetic API in a separate terminal:

```sh
uv run --locked python scripts/demo_launcher.py api --port 8001
```

## Try the three paths

Enter these requests in the UI:

1. `Jaki jest najnowszy kurs USD?`
   - Expect a simulated USD rate, dated and labelled as synthetic.
   - Open the source details and confirm that the source is marked
     `SIMULATED (synthetic demo)`, not NBP.
2. `Jaki jest mój limit IKZE w 2026 roku?`
   - Expect a clarification asking whether you operate a business.
3. `Jaki był kurs USD dnia 2026-12-20?`
   - Expect abstention because the exact date is unavailable.
   - Confirm that the refusal has no numeric amount or citation.

The recorded synthetic example for the first request returned 4.1234 PLN per
USD, dated 2026-12-24. This fixture is simulated and must not be presented as a
live NBP rate.

## Check the API

The same prompts can be sent to the loopback API's `/query` endpoint. A previous
synthetic exercise observed the same `answer`, `clarify`, and `abstain`
decisions in the UI and API. The API also supports `/query/stream`; the recorded
stream checks ended with a result event followed by `[DONE]`.

## Limits

This walkthrough demonstrates application paths and synthetic source
disclosure. It does not validate live NBP access, real financial values, or
financial advice. Do not use personal data during the synthetic demo.
