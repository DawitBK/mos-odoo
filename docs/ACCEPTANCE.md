# Acceptance scripts

One script per flow. Each step names the person, the screen and the button, and what must be seen. Use the demo accounts from
`tools/provision.mjs` (`mos.<role>@examplecorp.com`) on the demo database. A step that does not show the expected result is a finding:
write down the script, step, what was seen and the document number.

Before a run: `tools/acceptance.sh <env file>` runs the same steps, with the same roles, as automated tests on a new empty database.
The scripts on screen are for the client's testers: except script 1 (`tools/ui-journey.mjs` drives it in a browser) they have not
been clicked through by a person.

Tester: ______  Date: ______  Result per script: pass / fail / blocked.

## 1. Wheat delivery, accepted
| Step | Who | Do | Expect |
|---|---|---|---|
| 1 | guard | Gate > Visits > New: plate, confirmed wheat purchase order; save; Start weighing | State "weighing"; a weigh ticket exists |
| 2 | guard | Record the first weighing (50 000), Record the second weighing (15 000) | Net 35 000 kg |
| 3 | verifier | Verify the weights (blind), enter both without seeing them | Ticket posted; it can no longer be edited |
| 4 | analyst | Open inspection, enter results inside the limits, Submit results | State "tested" |
| 5 | lab manager | Lab > Inspections > Usage decision: accept | Decided; the analyst could not do this step |
| 6 | guard | Prepare goods receipt | A receipt for 35 000 kg (less any deduction) |
| 7 | storekeeper | Confirm the receipt | Stock up by that quantity |
| 8 | guard | Clear exit, Record exit | Visit "exited" |

## 2. Delivery rejected
| Step | Who | Do | Expect |
|---|---|---|---|
| 1-4 | guard, verifier, analyst | As script 1, with moisture far above the limit | The failed parameter is marked |
| 5 | lab manager | Usage decision: reject, with a note | Visit rejected; no "Prepare goods receipt" result, no stock, no payment draft |
| 6 | admin | Procurement > Purchase orders | The order still waits for the full quantity |

## 3. Quarantine (goods in before the lab decides)
| Step | Who | Do | Expect |
|---|---|---|---|
| 1 | guard | New visit with flow "B" and the number of bags | Visit "arrived" |
| 2 | storekeeper | Receive into quarantine, 4 900 kg | Quarantine stock 4 900; free stock unchanged |
| 3 | storekeeper | Receive the same visit again | Refused |
| 4 | guard | Clear exit, Record exit | Allowed before the lab decides |
| 5 | analyst, lab manager | Results, then accept with 2 % deduction and a reason | Quarantine 0; free stock 4 900; payable 4 802 kg |

## 4. Lab-led receipt (gate switched off)
| Step | Who | Do | Expect |
|---|---|---|---|
| 1 | analyst | Open the lab intake: order, plate, gross 48 000, tare 14 000, delivery note | Net 34 000; weighing marked provisional; inspection open |
| 2 | analyst, lab manager | Results, accept | Decided |
| 3 | guard | Prepare goods receipt | Receipt for 34 000 kg |
| 4 | storekeeper, guard | Confirm the receipt; Clear exit; Record exit | Stock up; visit "exited" |

## 5. Milling run
| Step | Who | Do | Expect |
|---|---|---|---|
| 1 | gate and lab roles | Receive 40 000 kg wheat into a silo (script 1) | One wheat batch of 40 000 with the supplier |
| 2 | production | Production > Milling runs > New: input 20 000, outputs including 15 000 flour; Complete run | Run "done"; wheat batch 20 000 left; flour batch 15 000 |
| 3 | production | Production > Trace a batch: the flour batch | Traces back to the wheat batch and its supplier |

## 6. Sale and dispatch
| Step | Who | Do | Expect |
|---|---|---|---|
| 1 | sales rep | Sales > Sales orders: order inside the credit limit; Confirm | Confirmed. An order over the limit must instead go to approval |
| 2 | sales rep | Prepare delivery; Release to the gate | Delivery "released" |
| 3 | guard, verifier | Weigh the truck empty and loaded (19 800 kg net); verify | Outbound ticket posted. Exit is refused before dispatch |
| 4 | sales rep | Dispatch and invoice | Invoice for 19 800 kg at the order price plus VAT; flour stock down by 19 800 |
| 5 | guard | Clear exit, Record exit | Visit "exited" |

## 7. Supplier payment
| Step | Who | Do | Expect |
|---|---|---|---|
| 1 | AP clerk | Payables > Supplier invoices: enter, Match to order and receipt | Payable; more than received shows as a variance |
| 2 | AP clerk | Payment vouchers > New with that invoice; Submit | Waiting for approval. Paying before approval is refused |
| 3 | finance manager (and general manager when the matrix asks) | Approve | Approved. The person who raised it cannot approve or pay it |
| 4 | cashier | Payments: pay a part, then the rest | "Partially paid", then "paid"; more than owed is refused; the payment cannot be edited or deleted |

## 8. Stock count
| Step | Who | Do | Expect |
|---|---|---|---|
| 1 | administrator | Set the parameter `mos_counts.require_review` to `True` | |
| 2 | storekeeper | Inventory control > Cycle counts > New; Start counting; enter 950 where the books say 1 000; Send for review | State "review"; the book quantity is hidden while counting (default) |
| 3 | storekeeper | Approve the count | Refused |
| 4 | inventory manager | Approve the count | A stock adjustment for the difference, which still needs its own approval before stock changes |

## 9. Period close
| Step | Who | Do | Expect |
|---|---|---|---|
| 1 | any user | Controls > Period close: set yesterday as the lock date for inventory | Refused |
| 2 | finance manager | The same | Lock date set |
| 3 | storekeeper | Stock adjustment dated yesterday; then one dated today | Yesterday refused; today allowed |
| 4 | finance manager | Move the lock date back | Refused |
| 5 | general manager | Move it back without a reason, then with one | Refused, then allowed; both changes are in the audit log |
