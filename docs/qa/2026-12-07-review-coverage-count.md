# Review field coverage counts

The review header counted ignored defaults and populated MISSING placeholders as
found fields, although its denominator and the dashboard exclude those values.
This could display more found fields than expected or disagree with the dashboard.

The header now counts populated, mapped fields with an applicable priority and a
status other than MISSING. A populated value held for review still counts as found;
this change does not approve that value or change automatic update eligibility.

The regression executes the actual component filter with applicable values,
ignored defaults, a missing placeholder, an unmapped value, and a blank value.
The old filter returned five found fields where two were applicable.

Validation: frontend review, dashboard, performance, field rules, ShareFile and
agent checks; TypeScript production build and built-app smoke check. Deployment
and live-browser verification are recorded separately in the release evidence.
