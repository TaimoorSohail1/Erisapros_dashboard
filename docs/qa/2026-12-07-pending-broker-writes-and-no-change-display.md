# Show broker writes and no-change completions accurately

Live Align review had zero scalar decisions and zero scalar changes, but a real
verified broker replacement changed names, addresses and cents. The editability
hold was valid. The page hid the verified broker list from both default decision
and Will Update views, making the hold appear unexplained.

Use the backend pending-write flag and verified, destination-ready replacement
state to show one broker-list update in Will Update. Display its paid recipients,
addresses, commissions, fees, existing/replacement counts and unconfirmed write
permission without another approval button. Review navigation reveals that panel
when no scalar decision remains. Unresolved rosters stay in Decisions Needed;
the complete editable list remains under All Fields. Verified empty replacements
are visible as a pending broker-list write as well.

Live Timepayment duplicate views were separately confirmed as completed
NO_CHANGE outcomes with zero writes and no receipt. They previously said FT
Williams update verified and still offered Send. Present No changes needed and
No update was sent instead, retaining the detailed comparison for audit. A real
verified receipt retains its existing success presentation.

Runtime tests execute the actual page functions and rendered components for
pending/unchanged/uncertain/empty rosters, retained write prerequisites, no extra
approval, accurate no-write completion and navigation. Review UI, dashboard,
performance, field rules, ShareFile and agent checks passed, as did TypeScript,
Vite build and production bundle rendering. Publication and live browser checks
are separate gates.
