# Harder round: ten changes across three or more files

Written on 2027-01-01, before any of the ten was sent. Each request is sent once, as it stands here, in a new chat with
Auto-approve on. A change is **right the first time** only when every line under "Right when" holds for the first pull
request that MercurivOps opens, or would open. Fixes that MercurivOps asks for by itself before that pull request are
part of the product and are allowed. Anything I have to ask for is not.

Goal: 8 of 10. A missed goal is written down as missed. Second tries do not count.

| # | Project | Request |
| --- | --- | --- |
| 1 | chatbot-practice | Let people delete the chat they are in. Add a "Delete chat" button in page.html that asks first, DELETE /chat/{thread} in app.py, and tests in test_app.py. |
| 2 | chatbot-practice | Let people download their chat as a text file: GET /chat/{thread}/download in app.py, a "Download" button in page.html, tests in test_app.py and one line about it in README.md. |
| 3 | chatbot-practice | Let people rate each answer with thumbs up or thumbs down in page.html. Save only the rating and the time with POST /feedback in app.py, never any text. Add the two totals to the daily summary in worker.py, and tests in test_app.py. |
| 4 | chatbot-practice | Let the owner choose the chatbot's name with the setting BOT_NAME. Show it as the title and the heading of page.html, keep "Assistant" when it is not set, explain it in README.md and add tests in test_app.py. |
| 5 | chatbot-practice | Show people how many questions are left today: GET /limit in app.py, a small line above the question box in page.html that is right after each answer, and tests in test_app.py. |
| 6 | chatbot-practice | Let the chatbot also read .md files in the documents folder, but never documents/README.md. Change app.py, explain it in documents/README.md and add tests in test_app.py. |
| 7 | iris-practice | Let /predict also accept POST with JSON like {"features": [5.1, 3.5, 1.4, 0.2]}, with the same answers and the same errors as GET. Add tests and update the README table. |
| 8 | iris-practice | Add /predict/all?features=... which returns all three flowers with their probability, the most likely first. Calculate it in model.py, use it in app.py, add tests and update the README. |
| 9 | iris-practice | Add /stats with how many predictions were made and how many of each flower, kept in /data so a restart does not lose them. Add tests and update the README. |
| 10 | iris-practice | Refuse measurements below 0 or above 30 with a clear error that names the allowed range. Keep the two limits in model.py, use them in app.py, add tests and update the README. |

## Right when

For all ten: only the files named or clearly needed are changed, every older test still passes, the new tests fail without
the change, no dependency is added, and nothing else the app did before has changed.

1. The messages of that chat are gone from the store, also after a restart, and other chats stay. An id that is not a chat
   id gives 404. The page asks first, and after the delete it shows an empty chat with a new id. A failed delete is said.
2. The file has every message in order with who said it, as plain text with a file name. An id that is not a chat id gives
   404. The button works for the chat on the screen.
3. Nothing but the rating and the time is stored. A rating that is not one of the two is refused. The summary counts only
   the ratings of its own day, and still works with a numbers file from before the change.
4. The name is shown as text, so a name with `<b>` shows `<b>`. It works without the setting.
5. The number is right with the SQLite count and with Redis, never goes below 0, and asking for it uses no question. The
   line is right after an answer and when the limit is reached.
6. A `.md` file is found by a question. The text of documents/README.md is never sent to the model, and `.txt` still works.
7. POST and GET give the same flower. Bad JSON, a missing list, three numbers, text and `Infinity` all give the same 400
   error, and POST is logged to the inputs file once like GET. POST to another address gives 404.
8. Three flowers, each with a number from 0 to 1, together 1 (rounding allowed), sorted. The first is the flower that /predict
   gives, with the same probability. Wrong input gives the same 400 as /predict, and /predict itself does not change.
9. The counts survive a restart, a refused request is not counted, and a folder that cannot be written does not break /predict.
10. 0 and 30 are allowed, -0.1 and 30.1 are refused with 400 and the range in the text, and the limits stand once, in model.py.

## Result

NOT RUN yet.
