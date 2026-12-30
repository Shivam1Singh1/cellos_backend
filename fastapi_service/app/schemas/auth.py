from pydantic import BaseModel, ConfigDict, Field, SecretStr


class LoginRequest(BaseModel):
	model_config = ConfigDict(extra="forbid")

	# Blank is allowed through on purpose: the service raises MissingCredentials
	# so the screen gets "enter both fields" rather than a schema complaint.
	usr: str = Field(default="", max_length=140)
	pwd: SecretStr = Field(default=SecretStr(""), max_length=256)
	# Supplied only on the second leg of a two-factor sign-in, alongside the
	# original credentials, which is what Frappe expects.
	otp: str | None = Field(default=None, min_length=1, max_length=16)
	tmp_id: str | None = Field(default=None, min_length=1, max_length=128)


class ForgotPasswordRequest(BaseModel):
	model_config = ConfigDict(extra="forbid")

	user: str = Field(min_length=1, max_length=140)


class SessionData(BaseModel):
	user: str
	full_name: str
	roles: list[str]
	# The scope the server resolved: all / hospital_admin / doctor / none.
	# Declared here or it is dropped - this model is what shapes the response,
	# so a field the backend sends but the schema omits never reaches the SPA.
	# Defaults to "none" so an older backend cannot widen anybody by omission.
	access: str = "none"


class MessageData(BaseModel):
	message: str


class HealthData(BaseModel):
	status: str
	service: str
