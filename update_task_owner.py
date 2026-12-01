import csv
import json
import mysql.connector

conn = mysql.connector.connect(
    host="localhost",
    user="root",
    password="",
    database="corelsupportaicallingapp"
)

cursor = conn.cursor(buffered=True)

with open("sfdc_task_create.csv", newline='', encoding='utf-8') as f:
    reader = csv.DictReader(f)

    for row in reader:
        call_sid = row["call_sid"]
        owner_name = row["Owner Name"]

        if not owner_name:
            continue

        cursor.execute("""
            SELECT response_body
            FROM sfdc_task_create
            WHERE call_sid=%s
        """, (call_sid,))

        result = cursor.fetchone()

        if result and result[0]:
            try:
                response_json = json.loads(result[0])

                # add/update taskOwner
                response_json["taskOwner"] = owner_name

                updated_response = json.dumps(response_json)

                cursor.execute("""
                    UPDATE sfdc_task_create
                    SET response_body=%s
                    WHERE call_sid=%s
                """, (updated_response, call_sid))

                print(f"Updated: {call_sid}")

            except Exception as e:
                print(f"Error in {call_sid}: {e}")

conn.commit()
cursor.close()
conn.close()

print("All records updated successfully.")