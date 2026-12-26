# SlotNow 3.0 — design milestone
Run `python3 -m venv .venv`, `source .venv/bin/activate`, `pip install -r requirements.txt`, then `python app.py`. Open the address printed by Flask.

New: photo-led homepage with search and bento metrics, collapsible original advanced search/radar, consistent shared design tokens, six-destination dock, authenticated wallet with monthly completed-service estimates. Existing booking, admin, maps, intelligence and PWA retained from 2.0. Wallet uses current catalog prices, not historical payments. No payment integration or separate provider role added. The homepage is an interpretation of the second design reference, not a pixel-identical reproduction.

Validation: Python compilation and Jinja template parsing passed. Flask not installed in build environment, so runtime/browser and security tests remain required. Do not deploy publicly before auditing authentication, CSRF, concurrency, demo accounts and external integrations.
