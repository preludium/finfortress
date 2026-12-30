# Financial calculations

The [calculation node](../agent/nodes/calculate.py) asks a chat model to choose a formula and extract inputs from the question and optional profile. The [Python calculators](../agent/tools/calculator.py) do not call external services. They cover IKE/IKZE limits, the IKZE tax deduction, capital gains tax (Belka tax), mortgage overpayment versus investing, cash allocation, BK2 overpayment and retirement projections.

Check the inputs and assumptions as well as the result. The IKE/IKZE table covers 2022-2026; unsupported years return no limit. Each IKE and IKZE row has a link to its official Monitor Polski publication. Cash allocation also requires an IKZE category before it reports a table-based limit. Calculations are illustrations, not investment, tax or legal advice.

## IKZE payout and early return

Do not treat an IKZE's qualifying payout as the same event as an early return. The [Act on Individual Retirement Accounts and Individual Retirement Security Accounts](https://eli.gov.pl/api/acts/DU/2024/707/text.html) distinguishes a payout from a return: under Art. 34(1), payout is available after age 65 and contributions in at least five calendar years (or to an entitled person after the saver dies); Art. 37 defines a return where the contract ends and payout/transfer conditions do not apply. This calculator does not estimate either event's tax. Its IKZE branch of `belka_tax()` only reports that it has not calculated Belka tax; do not infer a payout tax rate or net amount from that result. Check current tax rules and the provider before acting.

## BK2: why overpayment saves at two rates

On an unsubsidised mortgage, reducing principal reduces interest at the contractual rate. The [original 2023 BK2 legislation](https://isap.sejm.gov.pl/isap.nsf/DocDetails.xsp?id=WDU20230001114), Art. 29 introducing Arts. 9a and 9b, set out a different schedule:

- **Subsidised period:** The first 120 scheduled principal-and-interest instalments have equal principal portions spread over the full term (*raty malejące*). Interest generally falls as the balance falls; the contractual rate is set in 60-month blocks. The subsidy is `outstanding principal × (BGK benchmark − 2%) / 12`. Lower principal reduces both gross interest and the subsidy. The benchmark is not necessarily the contractual rate, so 2% is a modelling assumption for the borrower rate, not a quoted all-in cost.
- **After the subsidy:** The borrower pays full contractual interest on the remaining balance. Equal instalments (*raty równe*) are the default unless the borrower requests otherwise. The payment can change when the subsidy ends and the schedule changes. An earlier overpayment lowers the balance entering this phase, so part of the saving comes later at the full rate.

## What `bk2_overpayment()` estimates

Supply current principal and proposed overpayment in PLN, the annual contractual rate divided by 12 as a decimal, and the scheduled subsidy-end and loan-end dates (`YYYY-MM-DD`). State whether the extra payment is a lump sum now or monthly. The model counts calendar months from today, uses current principal divided by remaining term for the monthly principal payment, and defaults to `0.02 / 12` monthly borrower interest during the subsidy. Recurring extras run only in the subsidised phase.

The simulation compares schedules with and without overpayment. After the subsidy, it uses a constant full rate and holds the baseline instalment fixed, so the lower balance shortens the term rather than reducing the instalment. It reports interest saved by phase and in total, months shortened and an approximate annual return. That return is total interest saved divided by extra principal and estimated years, not an IRR or a discounted cash-flow comparison.

The `overpay` or `invest` output compares this estimate with a hypothetical gross annual investment return (7% by default), reduced by a flat 19% for the taxable-account case or left unchanged for the IKE scenario. It does not account for rate changes, lender fees, investment volatility or the loss of access to cash used to repay principal.

## Subsidy risk: check with the lender

In the original law, partial early repayment could end subsidies. The exceptions in Art. 9b(12)(3)(j) included repayment after three years, repayment of the guaranteed portion, repayment plus own contribution within PLN 200,000, or that month's extra payment plus the regular instalment paid not exceeding the first instalment net of subsidy.

`subsidy_at_risk` is only a heuristic. The code counts whole calendar months, skips the lock-in test if no origination date is supplied, and does not model the guarantee or prior overpayments. It compares the extra payment alone with an estimated current net instalment, not the combined payment against the first net instalment. It checks the own-contribution cap only for lump sums. Estimated savings do not subtract lost subsidies even if the flag is set. Confirm the current rules and the lender's calculation before making an overpayment.
