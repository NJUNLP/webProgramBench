"""Exercise the native XLSX template append path inside the website container.

The ground test image has no pandas/openpyxl, so this script runs in the target
container, downloads the template the application generated at startup
(``/media/upload_example/supplier_en.xlsx``), appends one supplier row, posts it
to the native ``*fileadd`` endpoint and confirms the row through PostgreSQL.
It deliberately does not call any ``initialize`` endpoint, which deletes
reference data for every tenant.
"""

import io
import json
import os
import sys

import pandas as pd
import psycopg2
import requests

BASE = "http://127.0.0.1"
MARKER = "WCS-XLSX-Marker-Supplier"


def main():
    username, password = sys.argv[1], sys.argv[2]
    login = requests.post(
        BASE + "/login/", json={"name": username, "password": password}
    )
    login.raise_for_status()
    account = login.json()["data"]
    headers = {
        "token": account["openid"],
        "operator": str(account["user_id"]),
        "language": "en-US",
    }
    template = requests.get(
        BASE + "/media/upload_example/supplier_en.xlsx", headers=headers
    )
    template.raise_for_status()
    frame = pd.read_excel(io.BytesIO(template.content))
    assert "Supplier Name" in frame.columns, list(frame.columns)
    row = {column: "" for column in frame.columns}
    row.update(
        {
            "Supplier Name": MARKER,
            "Supplier City": "shanghai",
            "Supplier Address": "Native template import",
            "Supplier Contact": "13000000000",
            "Supplier Manager": "Template Manager",
            "Supplier Level": 1,
        }
    )
    frame = pd.concat([frame, pd.DataFrame([row])], ignore_index=True)
    buffer = io.BytesIO()
    frame.to_excel(buffer, index=False)
    response = requests.post(
        BASE + "/uploadfile/supplierfileadd/",
        headers=headers,
        files={
            "file": (
                "supplier_en.xlsx",
                buffer.getvalue(),
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
    )
    response.raise_for_status()
    payload = response.json()
    assert payload.get("detail") == "success", payload
    connection = psycopg2.connect(
        host=os.environ.get("PGHOST", "database"),
        port=os.environ.get("PGPORT", "5432"),
        dbname=os.environ.get("PGDATABASE", "website"),
        user=os.environ.get("PGUSER", "website"),
        password=os.environ.get("PGPASSWORD", "website"),
    )
    with connection:
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT count(*) FROM supplier WHERE openid=%s AND supplier_name=%s",
                (account["openid"], MARKER),
            )
            count = cursor.fetchone()[0]
    assert count == 1, count
    print(
        json.dumps(
            {
                "native_template": "media/upload_example/supplier_en.xlsx",
                "columns": list(frame.columns),
                "appended_rows": 1,
                "marker": MARKER,
                "database_rows": count,
            }
        ),
        flush=True,
    )


if __name__ == "__main__":
    main()
