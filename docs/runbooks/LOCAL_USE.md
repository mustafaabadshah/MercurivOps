# MercurivOps on your own computer

Needs Docker Desktop, Node, the `.venv-agent` Python environment and a `.env` file with the model and Open Connector settings.

- **Start:** double-click `Start MercurivOps.cmd` in the project folder, then use <http://127.0.0.1:3000>.
- **Stop:** double-click `Stop MercurivOps.cmd`. Apps you started in Docker keep running.
- **Your data:** `.mercurivops\data` in your Windows user folder. It holds the database and the key that encrypts its secrets.
- **Backups:** one is made at every start; the newest 7 are kept, and the first of each of the last 7 days. They are in `mercurivops-backups` beside the project folder, or in `.mercurivops\backups` when the project is on the same drive as Windows. That can still be the same disk, so copy one elsewhere if losing this computer would matter. A backup holds the key, so keep it private.
- **Restore:** stop MercurivOps, then run `.venv-agent\Scripts\python.exe scripts\local_data.py restore <backup folder>`. The data it replaces is kept beside it.
- **Logs:** `.mercurivops\logs`.
