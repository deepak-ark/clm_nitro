- `<ide_opened_file>The user opened the file d:\codebase\CoralSupportExotelCalling\main.py in the IDE. This may or may not be related to the current task.</ide_opened_file>` 

- `in this application in the followup call which automatically runs where is the sfdc ticket is being created .please get me the code file name function name so that i can put some conditions manually` 

- `Searched for 1 pattern (ctrl+o to expand)` 

- `Lots of backup copies. Focus on the live files.` 

- `Searched for 2 patterns (ctrl+o to expand)` 

- `Let me see the caller function containing lines 1748–1781.` 

- `Read 1 file, ran 3 shell commands (ctrl+o to expand)` 

- `The SFDC ticket for the automatic follow-up call is created in services/followup_calling.py. The Salesforce API call itself is in services/salesforce_api.py.` 

- `How a call reaches ticket creation` 

`1. schedule_followup_call_data_processing() (services/followup_calling.py#L1795) starts processing after a follow-up call ends. The background loop _auto_reprocess_loop()` 

- `(services/followup_calling.py#L1936) also re-runs it for calls that need reprocessing. 2. Both call process_followup_call_data(call_sid)` 

- `(services/followup_calling.py#L1669). This is the main place to put conditions:` 

- `At lines 1756–1768 (services/followup_calling.py#L1756-L1768) it gets` 

   - `ticket_verdict from DeepSeek. That function is` 

   - `classify_ticket_need_with_deepseek() in` 

   - `services/call_outcome_validator.py:317` 

   - `(services/call_outcome_validator.py#L317).` 

- `At lines 1770–1782 (services/followup_calling.py#L1770-L1782) it calls the four ticket-creator functions below, one after another.` 

- `The four ticket-creator functions (all in followup_calling.py)` 

|`┌───────────────┬────────────────────────────┬───────────────────────────┐`<br>`│  Ticket type  │          Function          │      Payload builder      │`<br>`├───────────────┼────────────────────────────┼───────────────────────────┤`|
|---|
|<br>`│ technical_sup │ _create_sfdc_task_for_tech │ _build_technical_callback │`<br>`│ port          │ nical_callback (services/f │ _sfdc_payload (services/f │`<br>`│               │ ollowup_calling.py#L1328)  │ ollowup_calling.py#L1286) │`<br>`├───────────────┼────────────────────────────┼───────────────────────────┤`|
|<br>`│ callback_requ │ _create_sfdc_task_for_call │ _build_callback_request_s │`<br>`│ est           │ back_request (services/fol │ fdc_payload (services/fol │`<br>`│               │ lowup_calling.py#L1193)    │ lowup_calling.py#L1152)   │`<br>`├───────────────┼────────────────────────────┼───────────────────────────┤`|
|<br>`│ not_decision_ │ _create_sfdc_task_for_not_ │ _build_not_decision_maker │`<br>`│ maker         │ decision_maker (services/f │ _sfdc_payload (services/f │`<br>`│               │ ollowup_calling.py#L1477)  │ ollowup_calling.py#L1435) │`<br>`├───────────────┼────────────────────────────┼───────────────────────────┤`|
|<br>`│               │ _create_sfdc_task_for_cert │ _build_certificate_not_re │`<br>`│ certificate_n │ ificate_not_received       │ ceived_sfdc_payload       │`<br>`│ ot_received   │ (services/followup_calling │ (services/followup_callin │`<br>`│               │ .py#L1601)                 │ g.py#L1566)               │`<br>`└───────────────┴────────────────────────────┴───────────────────────────┘`|



```
  Each creator function works in this order:
```

`1. It checks ticket_verdict (the DeepSeek category).` 

`2. It checks sfdc_task_create_log_exists_for_type() so the same call doesn't get a duplicate ticket.` 

`3. It builds the payload.` 

`4. It calls create_salesforce_task(payload). This is at line 1257` 

- `(services/followup_calling.py#L1257), 1406` 

- `(services/followup_calling.py#L1406), 1537` 

- `(services/followup_calling.py#L1537) and 1637` 

- `(services/followup_calling.py#L1637).` 

`5. It logs the result with insert_sfdc_task_create_log().` 

```
  The actual HTTP POST to Salesforce is create_salesforce_task()
  (services/salesforce_api.py#L75) in services/salesforce_api.py.
```

```
  Where to put your conditions
```

- `For a condition on one ticket type: add it near the top of that creator function, before the sfdc_task_create_log_exists_for_type check. Use return to skip the ticket.` 

- `For a condition on all follow-up tickets: wrap the four await` 

- `_in_thread(...) calls at followup_calling.py:1770-1782` 

- `(services/followup_calling.py#L1770-L1782).` 

- `For a condition on every Salesforce task anywhere in the app: put it inside create_salesforce_task(). That function may also be used outside the follow-up flow.` 

```
  The repo has many dated backup copies, such as followup_calling_16oct.py and
  followup_calling-24-09-26.py. Only services/followup_calling.py is imported by
  the live code (main.py:94 (main.py#L94) and the routes), so make your edits
  there.
```

