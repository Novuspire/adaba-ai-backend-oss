"""Safe display labels; legal identity is disclosed separately per case."""


def survivor_display_name(case=None, alias=None):
    recorded = getattr(case, "survivor_alias", None)
    return (alias or "").strip() or (recorded or "").strip() or (
        f"Survivor {case.case_no}" if case else "Survivor")


def account_display_name(user):
    if user.role == "survivor":
        return survivor_display_name(alias=user.survivor_alias)
    return " ".join(filter(None, [user.first_name, user.last_name])).strip() or user.email
