from pydantic import BaseModel, ConfigDict, Field


class NewHospital(BaseModel):
	"""Add-hospital form.

	Only fields that exist on Customer are accepted. The old modal posted
	`custom_address_line1` and `custom_state`, which are not Customer fields
	and were silently dropped; the spellings here are the ones that store.

	`extra="forbid"` so a typo in a field name is a 400 rather than another
	value that quietly goes nowhere.
	"""

	model_config = ConfigDict(extra="forbid")

	customer_name: str = Field(min_length=1, max_length=140)
	custom_hospital_type: str = Field(min_length=1)
	customer_type: str | None = None
	territory: str | None = None
	custom_hospital_id_uhid: str | None = None
	custom_hospital_branch: str | None = None
	custom_postal_code: str | None = None
	custom_address_line_1: str | None = None
	custom_stateprovince: str | None = None
	custom_district: str | None = None
	custom_funding_categories_for_patients: list[str] = Field(default_factory=list)
