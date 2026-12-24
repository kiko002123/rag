"""Run locally in a new private directory. Transfer only the SQL digest to the operator."""
import hashlib
import secrets
from pathlib import Path


def main():
    root=Path.cwd()
    if any((p/".git").exists() for p in (root,*root.parents)):
        raise SystemExit("choose a private directory outside Git")
    token=secrets.token_urlsafe(32)
    fingerprint=hashlib.sha256(token.encode()).hexdigest()
    with (root/"首次设置管理员.html").open("x",encoding="utf8") as html:
        html.write('<meta charset=utf-8><meta name=referrer content=no-referrer>'
                   f'<a href="http://127.0.0.1:18094/#/setup/{token}">打开知序 · 设置首位管理员</a>')
    with (root/"init.sql").open("x",encoding="ascii") as sql:
        sql.write(f"UPDATE ws_config SET bootstrap='{fingerprint}' WHERE s='b11-demo' AND bootstrap IS NULL "
                  "AND NOT EXISTS (SELECT FROM ws_user WHERE s='b11-demo');")


if __name__=="__main__":
    main()
