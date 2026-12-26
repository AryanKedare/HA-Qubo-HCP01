# Manual sign-in and authentication recovery, 0.4.5

The owner sees an existing Qubo entry with "Failed to set up: Sign in to Qubo again", but reports no pending Repairs. The integration implemented automatic reauthentication but did not implement HA's manual Reconfigure entry point. That left no direct sign-in action when the expected repair was absent.

## Inspected HA 2026.12.3 behavior

`ConfigEntry.supports_reconfigure` checks for the flow handler's `async_step_reconfigure` method. `async_start_reauth_if_available` returns early when the integration's handler is absent from HA's HANDLERS registry. The public `async_start_reauth` helper initializes the flow itself and creates a repair issue for an incomplete flow; it deduplicates active reauth/reconfigure flows. Thus relying solely on setup's ConfigEntryAuthFailed handler can leave a cold handler-registry case without a sign-in flow. The owner's exact registry state was not observed.

## Correction

Version 0.4.5 exposes Reconfigure on the existing entry and shares the normal email/password and phone/SMS flows. Both manual and automatic renewal enforce the existing account's unique ID, reuse the saved login-device ID, merge new tokens into existing data and reload the entry. Camera selection, options and saved registered stream choices are preserved. No password or OTP is stored, and displaying the choice menu sends no SMS.

Setup authentication failures now explicitly call HA's public reauth starter at token restore, discovery and initial coordinator-refresh boundaries, including ConfigEntryAuthFailed raised by the coordinator. No HA core patch, registry mutation or synthetic repair issue is used in production.

Tests exercise the real ConfigFlow/ConfigEntry helpers with fictitious network results. They cover successful and wrong-account manual renewal by both methods, plus a cold-registry setup failure that starts the real reauth helper and reaches repair creation. Actual credentials, SMS and the owner's UI were not accessed. Update and restart HA before using the new Reconfigure action.
