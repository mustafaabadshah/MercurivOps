# Document planning handoffs

For requests solely about drafting or reviewing a document, specialists may return a JSON object with this shape.

```json
{
  "contract_version": "document-planning-handoff.v1",
  "findings": ["The guide needs a frequently asked questions section."],
  "unknowns": ["Who maintains the guide?"],
  "evidence_refs": ["onboarding-notes.md"]
}
```

The runtime records a recognized report alongside the specialist result. Each list is limited to 12 strings of up to 500 characters. Unstructured replies remain ordinary specialist summaries. References and findings are reported by the specialist and require independent verification.

Chat displays saved findings and open questions when a report exists. **Refresh saved progress** reads the persisted run snapshot. It does not restart a specialist or replay work. Executions displays the recorded plan and its recorded status. A missing decision remains unknown.

Interrupted runs can retain partial findings. A later recorded outcome appears after refreshing. Live model compliance and actual review resumption require separate qualification.
