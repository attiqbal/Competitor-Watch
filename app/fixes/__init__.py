"""One-click fixes: turn audit findings into changes the owner approves, then apply them.

How it fits together:
- shopify.py   connect a Shopify store (OAuth, expiring offline tokens), read store data, write fixes
- drafts.py    write the new text (AI when ANTHROPIC_API_KEY is set, plain rules otherwise),
               always from the store's real data and the owner's own facts, never invented claims
- engine.py    scan a store for fixable problems, keep each fix's before/after, apply approved
               fixes, undo them. Nothing is written to a store until the owner approves it.
- paste.py     for sites that aren't on Shopify: ready-to-paste fixes with steps for their platform
- store.py     database access for connections, fixes and "done for you" requests
- routes.py    the /fixes pages, Shopify install/callback and Shopify's webhooks

Product structured data (JSON-LD) is added by the theme app extension in shopify-app/, which the
owner switches on in the theme editor (an app embed). No theme code is edited.
"""
