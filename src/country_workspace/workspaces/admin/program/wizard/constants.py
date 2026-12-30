from django.utils.translation import gettext_lazy as _

from country_workspace.contrib.hope import constants as hope_constants
from country_workspace.models import Household, Individual
from country_workspace.models.program import BeneficiaryScope

SCOPES: dict[BeneficiaryScope, type[Household] | type[Individual]] = {
    BeneficiaryScope.HOUSEHOLD: Household,
    BeneficiaryScope.INDIVIDUAL: Individual,
}

BUILTIN_CHECKER_NAMES = {name for _, name in hope_constants.CHECKER_DEFAULTS.values()}
GROUPS = {hope_constants.DOCUMENT_FIELDSET_NAME, hope_constants.ACCOUNT_FIELDSET_NAME}
TEMPLATES = GROUPS | {
    hope_constants.HOUSEHOLD_FIELDSET_NAME,
    hope_constants.INDIVIDUAL_BASE_FIELDSET_NAME,
    hope_constants.INDIVIDUAL_FIELDSET_NAME,
    hope_constants.PEOPLE_FIELDSET_NAME,
    hope_constants.ADMINAREAS_FIELDSET_NAME,
}

HELP_TEXTS = {
    "beneficiary_validator": _(
        "FullHouseholdValidator checks the household head and collectors. NoopValidator skips these checks. "
        "The DataChecker still validates each record in both cases."
    ),
    "alien_validation_enabled": _(
        "Fields that are not defined in the DataChecker will cause validation errors "
        "unless selected under Alien Fields to Ignore."
    ),
    "data_checkers": _(
        "A DataChecker defines the fields for a record, which ones are required and what values they accept. "
        "Choose a DataChecker as a starting point and customise its fields in the following steps."
    ),
    "columns": _(
        "Choose which columns appear in the %(label)s list. Your selection applies to everyone using this programme "
        "and does not affect imports, validation or the Excel template."
    ),
    "defaults": _(
        "During import or reprocessing, Country Workspace uses the default only if the field is missing "
        "or its value is null. Saving a default does not change existing records."
    ),
    "documents": _("Select a document type or enter one supported by HOPE. All fields for that type will be added."),
    "accounts": _("Select an account type or enter one supported by HOPE. All fields for that type will be added."),
    "group_default": _("This default applies even if the record has no other details for this document or account."),
    "fields": _("Imports use Field Name. Users see the Label. Required fields must have a valid value."),
    "add_field": _(
        "Choose a type based on the expected value. For example, use CharField for text, "
        "IntegerField for whole numbers or DateField for dates."
    ),
    "alien_fields": _(
        "Country Workspace removes the selected fields during import and reprocessing. "
        "This happens even when Alien Validation is off. Enter field names as they appear after mapping."
    ),
    "checker": _(
        "This programme gets its own DataChecker so future changes do not affect other programmes. "
        "A copy may be created even if you have not changed any fields."
    ),
    "switch_checker": _(
        "The previous DataChecker will be kept. This programme will use the new checker's fields and rules."
    ),
    "mappings": _(
        "Mapping importers match incoming field names to DataChecker fields. "
        "For example, dob=birth_date maps dob to birth_date."
    ),
    "copy_mappings": _("Select the mappings to copy to the new DataChecker for future imports and reprocessing."),
}
