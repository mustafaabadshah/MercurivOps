# Frontend qualification

The approved design and shared WorkspaceApp remain the base. The saved approval-popup screenshot shows composer and notification overlap, an open response-options menu, long IDs and escaped fixture text.

| Observation | Diagnosis and treatment |
|---|---|
| Composer covers approval | Confirmed positioning defect. Changed sticky composer to document flow |
| Notification covers settings | Confirmed floating layer conflict. Review notice now occupies flow space above composer. Response options reserve space inside the composer |
| Competing approval surfaces | Notification remains review navigation only. Repeated links hidden while notice visible; actual consent remains on the exact operation |
| Internal IDs dominate patch | Nested under expandable Technical details. File paths/content/diff remain reviewable |
| Raw fixture markup | Deliberate XSS fixture. HTML remains escaped, never injected |
| Provider initials | Intentional placeholder visual. Genuine logo assets absent; acquisition/attribution pending |
| Planned availability | Planned entries use non-connectable rendering and Planned text |
| Mode/task controls | Auto remains default. Ask/Plan/Execute affect restrictions/routing, retain until behavior and UX qualified |
| Suggestions | Draft-only follow-up, no permission effect. Generic suggestion relevance still needs customer validation |

Added deterministic desktop/narrow and light/dark geometry assertions to the controlled patch journey, checking review against composer and menu. Also assert raw HTML has no rendered bold element. Existing journey covers review notification → still PENDING → explicit approval → worker evidence, keyboard, history and saved receipts. Native parity must exercise the changed shared components on a freshly built executable. Evidence and exact outcomes are in report 09. Logo replacement, assistive technology breadth and a fully persistent composer layout remain deferred for owner review.

The first geometry version selected a hidden context menu. Visual inspection of its screenshot caught a remaining visible response-menu overlap. The selector was corrected to the open menu and that menu now uses normal flow. Early geometry passes do not qualify the final visible-menu fix. Final-browser-layout.log records its rerun.
