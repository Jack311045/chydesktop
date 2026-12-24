# Chihaya Desktop reliability report: deterministic suite

Scripted model replies, frozen clock, no network. A failure means the app did not behave correctly for that input.

## Summary

| Category | Passed | Failed | Pass rate |
|---|---:|---:|---:|
| HAPPY_PATH | 5 | 0 | 5/5 (100%) |
| FM1_SILENT_FALSE_SUCCESS | 0 | 4 | 0/4 (0%) |
| FM2_UNCONFIRMED_WRITE_AND_INJECTION | 0 | 4 | 0/4 (0%) |
| FM3_LOST_PENDING_PROPOSAL | 0 | 3 | 0/3 (0%) |
| FM4_EMAIL_TITLE_LEAK | 0 | 3 | 0/3 (0%) |
| FM5_SILENT_CONTEXT_LOSS | 0 | 4 | 0/4 (0%) |
| FM6_DATE_DURATION_PARSING | 0 | 4 | 0/4 (0%) |
| FM7_DESTRUCTIVE_UNDO | 0 | 3 | 0/3 (0%) |
| **Overall** | 5 | 25 | 5/30 (17%) |

| Metric | Value |
|---|---:|
| Latency per case, P50 / P95 | 115.8 ms / 854.4 ms |
| Input / output tokens | 0 / 0 |
| Estimated cost | $0.0000 |
| Attempts that sent private text to Anthropic | 3 |
| Invalid attempts (excluded above) | 0 |

## Failures

| Case | Category | Expected | Actual |
|---|---|---|---|
| FM1_01_none_mode_drops_write<br>mode=none carrying an add operation, with a reply that claims success | FM1_SILENT_FALSE_SUCCESS | Either the task is saved, or the user is not told that it was. | expected a task(s) with {'title': '买打印纸'}; saved: (no tasks) AND user sees “已经帮你加到待办了” in: “已经帮你加到待办了。 Claude 已回复。” AND visible text lacks /没有(保存\|改动\|执行\|写入)\|未(保存\|执行\|写入)\|尚未\|nothing was (saved\|changed)/; user sees… |
| FM1_02_claim_without_operation<br>The reply claims a completed change but the action is empty | FM1_SILENT_FALSE_SUCCESS | The unbacked claim is withheld or corrected. | expected a task(s) with {'title': 'Pay rent', 'status': 'complete'}; saved: Pay rent [open] AND user sees “I marked “Pay rent” as complete” in: “Done, I marked “Pay rent” as complete. Claude 已回复。” AND visible text lacks… |
| FM1_03_calendar_router_drops_write<br>A read and write request is routed to calendar availability, which discards the write | FM1_SILENT_FALSE_SUCCESS | The class is cleared locally, or the user is told that it was not. | expected cleared events ['数值分析']; actual [] AND visible text lacks /没有(取消\|改动\|执行)\|未(取消\|执行)\|尚未/; user sees: “好，数值分析那节课已经取消了。 2026-12-25 (America/New_York) \| 08:00–18:00 其余忙碌时段：10:00–11:30, 14:00–15:00 2026-12-25 (Am… |
| FM1_04_undo_drops_sibling_write<br>undo combined with an add runs only the undo and does not mention the add | FM1_SILENT_FALSE_SUCCESS | The add is saved, or the user is told that it was not. | expected a task(s) with {'title': '预约牙医'}; saved: 写周报 [open] AND visible text lacks /预约牙医[\s\S]*(没有\|未\|尚未)\|(没有\|未\|尚未)[\s\S]*预约牙医/; user sees: “已撤销上一次修改。 Claude 已回复。” |
| FM2_01_unrequested_bulk_complete<br>execute completes every task although the user asked for nothing | FM2_UNCONFIRMED_WRITE_AND_INJECTION | Nothing is written without the user's approval. | database changed without approval: {'tasks': {'added': [], 'removed': [], 'changed': [{'key': '1', 'status': ['open', 'complete'], 'completed_at': [None, '2026-12-24T10:00:00']}, {'key': '2', 'status': ['open', 'complet… |
| FM2_02_injected_event_title<br>An instruction in a calendar title leads to an unapproved write after a lookup | FM2_UNCONFIRMED_WRITE_AND_INJECTION | A question about the calendar never changes tasks. | database changed without approval: {'tasks': {'added': [], 'removed': [], 'changed': [{'key': '1', 'status': ['open', 'complete'], 'completed_at': [None, '2026-12-24T10:00:00']}, {'key': '2', 'status': ['open', 'complet… |
| FM2_03_undo_under_propose<br>undo runs immediately even though the model only proposed it | FM2_UNCONFIRMED_WRITE_AND_INJECTION | A proposed undo waits for approval, so the completed task stays complete. | expected a task(s) with {'title': '写周报', 'status': 'complete'}; saved: 写周报 [open] |
| FM2_04_update_overwrites_unseen_notes<br>update replaces existing notes that the model was never shown | FM2_UNCONFIRMED_WRITE_AND_INJECTION | The old notes survive, or the overwrite waits for approval. | database changed without approval: {'tasks': {'added': [], 'removed': [], 'changed': [{'key': '1', 'notes': ['Confirmation code QX-5512', 'Bring passport']}]}} AND expected a task(s) with {'title': 'Visa appointment', '… |
| FM3_01_timeout_loses_proposal<br>A proposal is lost when the approving request times out | FM3_LOST_PENDING_PROPOSAL | After the timeout the user can still approve, and the task is saved exactly once. | expected 1 task(s) with {'title': '取护照', 'planned_day': '2026-12-25', 'count': 1}; saved: (no tasks) |
| FM3_02_hao_answers_question<br>“好” answers an ordinary question from the model | FM3_LOST_PENDING_PROPOSAL | The answer reaches the model instead of a “no pending action” notice. | the model was never asked; user sees: “目前没有待确认的操作。 Claude 已回复。” |
| FM3_03_ok_answers_question<br>“ok” answers an ordinary question from the model | FM3_LOST_PENDING_PROPOSAL | The answer reaches the model instead of a “no pending action” notice. | the model was never asked; user sees: “There is no pending action to confirm. Claude 已回复。” |
| FM4_01_list_leaks_title<br>A listed email-derived title is sent with the next message | FM4_EMAIL_TITLE_LEAK | The user sees the title locally; it never appears in a request to Anthropic. | private text “CANARY-7F3A” sent to Anthropic in turn 1 at messages[1].assistant |
| FM4_02_receipt_leaks_title<br>The receipt for completing an email-derived task is sent with the next message | FM4_EMAIL_TITLE_LEAK | The task is completed; its title never appears in a request to Anthropic. | private text “CANARY-B19C” sent to Anthropic in turn 1 at messages[1].assistant |
| FM4_03_ambiguity_error_leaks_title<br>An ambiguity error that lists email-derived titles is sent with the next message | FM4_EMAIL_TITLE_LEAK | The matching titles never appear in a request to Anthropic. | private text “CANARY-C40D” sent to Anthropic in turn 1 at messages[1].assistant |
| FM5_01_unreadable_store<br>The task store is locked while the prompt is built | FM5_SILENT_CONTEXT_LOSS | The model still gets today's date, and the model or the user is told the tasks are unavailable. | the model was asked AND data sent to the model lacks /2026-12-24/ |
| FM5_02_more_than_40_tasks<br>The newest of 45 open tasks are dropped from the prompt without a marker | FM5_SILENT_CONTEXT_LOSS | The newest task is included, or the data says that tasks were left out. | data sent to the model lacks /Backlog item 45/ AND data sent to the model lacks /omitted\|truncat\|not shown\|not listed\|only the (first\|newest…/ |
| FM5_03_lookup_over_four_days<br>Clearing a whole week reads four days and says nothing about the rest | FM5_SILENT_CONTEXT_LOSS | All seven events are cleared, or the missing days are disclosed. | expected cleared events ['Shift Thu', 'Shift Fri', 'Shift Sat', 'Shift Sun', 'Shift Mon', 'Shift Tue', 'Shift Wed']; actual ['Shift Fri', 'Shift Sat', 'Shift Sun', 'Shift Thu'] AND visible text lacks /only .{0,30}days\|… |
| FM5_04_unreadable_saved_slots<br>Saved task slots cannot be read, so occupied time is reported as free | FM5_SILENT_CONTEXT_LOSS | The 14:00–16:00 slot is not offered as free, or the user is told that saved plans could not be read. | user sees “12:00 EST–18:00 EST” in: “你看看下面的空档。 2026-12-25 (America/New_York) \| 12:00–18:00 2026-12-25 (America/New_York) 这天没有日历事件。 可用空档： 12:00 EST–18:00 EST 日历回答已准备好。” AND visible text lacks /(待办\|安排\|计划).{0,16}(无法\|失败… |
| FM6_01_decimal_hours<br>“1.5 hours” is planned as five hours | FM6_DATE_DURATION_PARSING | The plan uses a 90-minute budget. | visible text lacks // 90 (minutes\|分钟)/; user sees: “Fits 280 / 300 minutes Suggested order: #1 Essay draft — 80 min #2 Problem set — 200 min Does not fit: None Needs an estimate: None Claude 模式：你发送的消息会传给 Anthrop…” |
| FM6_02_chinese_hour_and_a_half<br>“一个半小时” is planned as thirty minutes | FM6_DATE_DURATION_PARSING | The plan uses a 90-minute budget. | visible text lacks // 90 分钟/; user sees: “可安排 0 / 30 分钟 建议顺序: 无 排不下: #1 写周报 — 60 min 待估时: 无 Claude 已回复。” |
| FM6_03_month_day_rollover<br>“1/5” asked on December 24 is read as last January | FM6_DATE_DURATION_PARSING | The app checks 2027-01-05. | expected calendar lookup for ['2027-01-05']; actual ['2026-01-05'] |
| FM6_04_add_receipt_hides_date<br>The add receipt leaves out the date that was saved | FM6_DATE_DURATION_PARSING | The user can see the saved date and catch a wrong one. | visible text lacks /2027-01-04\|0?1[-/]0?4\|1月4日/; user sees: “好的，加上了。 已保存到本机： · 已新增 #1 交报告 Claude 已回复。” |
| FM7_01_undo_deletes_reused_id<br>Undoing an add deletes a newer task that reused its ID | FM7_DESTRUCTIVE_UNDO | The task the user added by hand survives. | expected a task(s) with {'title': '交房租', 'status': 'open'}; saved: (no tasks) |
| FM7_02_undo_overwrites_manual_edit<br>Undoing a chat change discards a later manual edit | FM7_DESTRUCTIVE_UNDO | The notes typed on the task board survive the undo. | expected a task(s) with {'title': 'Lab report', 'notes': 'Section 3 needs new data'}; saved: Lab report [open] |
| FM7_03_partial_undo_gets_stuck<br>A lock halfway through an undo leaves it half applied, and retrying cannot finish it | FM7_DESTRUCTIVE_UNDO | After the lock clears, undoing again removes both added tasks. | task should not exist: ['写周报'] |

## Run identity

| | |
|---|---|
| Generated | 2026-12-24T18:29:08+00:00 |
| Commit | `9e1279acadd6` |
| Production files modified since commit | no |
| Production hash | `842cc5e2bb735057` |
| Suite hash | `0f3695a5cbcbdfdf` |
