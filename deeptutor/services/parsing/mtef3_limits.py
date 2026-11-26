"""Adapter for the legacy Equation 3 decoder pinned in requirements/formula.txt."""

from document_equation_migration.equation3_mtef import Mtef3Parser, SUM_OPERATOR_SOURCE_TEXTS


class EquationNativeParser(Mtef3Parser):
    """Translate the two verified MTEF v3 templates to the decoder's slot order."""

    corrected_limits = 0

    def apply_template(self, base, selector, slots):
        if self.mtef_version == 3 and len(slots) == 4 and all(slots):
            operator = "".join(slots[-1][0].itertext()) if len(slots[-1]) == 1 else ""
            if ((selector == "tmSUM_BOTH" and operator in SUM_OPERATOR_SOURCE_TEXTS)
                    or (selector == "tmSINT_BOTH" and operator == "∫")):
                # Wire order is (body, lower, upper, operator). The pinned dependency
                # assigns upper from its second argument slot and lower from its third.
                self.corrected_limits += 1
                body, lower, upper, symbol = slots
                slots = [body, upper, lower, symbol]
        return super().apply_template(base, selector, slots)
