"""The Cognito calls this machine does not serve, each with the reason in a plain sentence.

A refused call gets Cognito's `OperationNotEnabledException` and the reason, and nothing is stored.
A call not named here and not built in amazon.py gets `OperationNotEnabledException` and a
sentence that says it is not served on this machine. The reasons are the ones the docs give in full.
"""

from app.cloud.call import Refused

HOSTED = "Hosted sign-in pages and their domains are not on this machine."
BRANDING = "Managed login branding is part of the hosted pages, which are not on this machine."
IMPORT = "User import jobs are not built on this machine; add users with AdminCreateUser."
WEBAUTHN = "Passkeys (WebAuthn) are not built on this machine."
DEVICES = "Remembered devices are not kept on this machine."
RISK = "Advanced security risk checks are not run on this machine."
LOGS = "Delivering logs to other services is not on this machine."
RECOVERY = "Point-in-time recovery is not on this machine; the app's own backups cover the data."
REPLICAS = "Replicas of a user pool are not on this machine."
TERMS = "Terms of use are not built on this machine."
CLIENT_DOCS = "Client metadata documents are not fetched on this machine."
OUTSIDE = "Outside identity providers (Google, SAML, OIDC) are not on this machine."
LINKED = "Linking outside logins to a user is not built on this machine."
RESOURCES = "Resource servers (custom scopes) are not built on this machine."
LIMITS = "Provisioned throughput is not on this machine."
SRP = "The SRP sign-in flow is not built on this machine; use USER_PASSWORD_AUTH."
SMS = "Text messages are not sent from this machine; use the email codes or TOTP."
CREDENTIALS = "This machine does not issue AWS credentials, so no identity can get them."
DEVELOPER = "Developer-authenticated identities are not built on this machine."
PRINCIPALS = "Principal tag mappings are not built on this machine."
TRIGGERS = "Lambda triggers cannot run on this machine, so a pool cannot use them."
DCR = "Dynamic client registration is not built on this machine."
KEYS = "Customer-managed encryption keys are not on this machine."
ISSUER = "A custom token issuer is not on this machine; the issuer is the pool's own address."
ACR = "Authentication context classes (ACR) are not built on this machine."
TIERS = "Pool tiers are not on this machine; the pool has the one tier this machine runs."
ANALYTICS = "Pinpoint analytics is not on this machine."
SECRETS_MANAGER = "Publishing client secrets to Secrets Manager is not on this machine."
ROTATION = "Refresh token rotation is not built on this machine; refresh tokens stay the same."
EMAIL_OTP = "Email one-time codes for MFA are not built on this machine."
NOT_BUILT = "This Cognito call is not served on this machine."

REFUSED: dict[str, str] = {
    "CreateUserPoolDomain": HOSTED,
    "DeleteUserPoolDomain": HOSTED,
    "DescribeUserPoolDomain": HOSTED,
    "UpdateUserPoolDomain": HOSTED,
    "GetUICustomization": HOSTED,
    "SetUICustomization": HOSTED,
    "AssociateManagedLoginBranding": BRANDING,
    "CreateManagedLoginBranding": BRANDING,
    "DeleteManagedLoginBranding": BRANDING,
    "DescribeManagedLoginBranding": BRANDING,
    "DescribeManagedLoginBrandingByClient": BRANDING,
    "DisassociateManagedLoginBranding": BRANDING,
    "ListManagedLoginBrandingAssociations": BRANDING,
    "ListManagedLoginBrandings": BRANDING,
    "UpdateManagedLoginBranding": BRANDING,
    "GetCSVHeader": IMPORT,
    "CreateUserImportJob": IMPORT,
    "DescribeUserImportJob": IMPORT,
    "ListUserImportJobs": IMPORT,
    "StartUserImportJob": IMPORT,
    "StopUserImportJob": IMPORT,
    "StartWebAuthnRegistration": WEBAUTHN,
    "CompleteWebAuthnRegistration": WEBAUTHN,
    "ListWebAuthnCredentials": WEBAUTHN,
    "DeleteWebAuthnCredential": WEBAUTHN,
    "ConfirmDevice": DEVICES,
    "ForgetDevice": DEVICES,
    "GetDevice": DEVICES,
    "ListDevices": DEVICES,
    "UpdateDeviceStatus": DEVICES,
    "AdminForgetDevice": DEVICES,
    "AdminGetDevice": DEVICES,
    "AdminListDevices": DEVICES,
    "AdminUpdateDeviceStatus": DEVICES,
    "SetRiskConfiguration": RISK,
    "DescribeRiskConfiguration": RISK,
    "AdminListUserAuthEvents": RISK,
    "AdminUpdateAuthEventFeedback": RISK,
    "UpdateAuthEventFeedback": RISK,
    "SetLogDeliveryConfiguration": LOGS,
    "GetLogDeliveryConfiguration": LOGS,
    "CancelPointInTimeRecovery": RECOVERY,
    "DescribePointInTimeRecovery": RECOVERY,
    "InitiatePointInTimeRecovery": RECOVERY,
    "ListPointInTimeRecoveries": RECOVERY,
    "StartPointInTimeRecovery": RECOVERY,
    "CreateUserPoolReplica": REPLICAS,
    "DeleteUserPoolReplica": REPLICAS,
    "ListUserPoolReplicas": REPLICAS,
    "UpdateUserPoolReplica": REPLICAS,
    "AssociateTerms": TERMS,
    "CreateTerms": TERMS,
    "DeleteTerms": TERMS,
    "DescribeTerms": TERMS,
    "DescribeTermsByClient": TERMS,
    "DisassociateTerms": TERMS,
    "ListTerms": TERMS,
    "ListTermsAssociations": TERMS,
    "UpdateTerms": TERMS,
    "CreateCIMDPolicy": CLIENT_DOCS,
    "DeleteCIMDPolicy": CLIENT_DOCS,
    "DescribeCIMDPolicy": CLIENT_DOCS,
    "ListCIMDPolicies": CLIENT_DOCS,
    "UpdateCIMDPolicy": CLIENT_DOCS,
    "ListClientMetadataURLs": CLIENT_DOCS,
    "UpdateClientMetadataURLState": CLIENT_DOCS,
    "CreateIdentityProvider": OUTSIDE,
    "DeleteIdentityProvider": OUTSIDE,
    "DescribeIdentityProvider": OUTSIDE,
    "GetIdentityProviderByIdentifier": OUTSIDE,
    "ListIdentityProviders": OUTSIDE,
    "UpdateIdentityProvider": OUTSIDE,
    "GetSigningCertificate": OUTSIDE,
    "AdminLinkProviderForUser": LINKED,
    "AdminDisableProviderForUser": LINKED,
    "CreateResourceServer": RESOURCES,
    "DeleteResourceServer": RESOURCES,
    "DescribeResourceServer": RESOURCES,
    "ListResourceServers": RESOURCES,
    "UpdateResourceServer": RESOURCES,
    "GetProvisionedLimit": LIMITS,
    "UpdateProvisionedLimit": LIMITS,
    "GetCredentialsForIdentity": CREDENTIALS,
    "GetOpenIdTokenForDeveloperIdentity": DEVELOPER,
    "LookupDeveloperIdentity": DEVELOPER,
    "MergeDeveloperIdentities": DEVELOPER,
    "UnlinkDeveloperIdentity": DEVELOPER,
    "GetPrincipalTagAttributeMap": PRINCIPALS,
    "SetPrincipalTagAttributeMap": PRINCIPALS,
}


# Pool settings that are refused when given, with the reason for each.
FEATURES: dict[str, str] = {
    "DcrConfiguration": DCR,
    "KeyConfiguration": KEYS,
    "IssuerConfiguration": ISSUER,
    "AcrConfiguration": ACR,
    "UserPoolTier": TIERS,
    "DeviceConfiguration": DEVICES,
}


def feature(text: str) -> Refused:
    """A refusal for a setting or a flow that this machine does not run."""
    return Refused("OperationNotEnabledException", text, 400)


def reason(op: str) -> str:
    """Why an operation is not served here. Every operation the cloud names and this part does
    not build has a sentence; the rest get the general one."""
    return REFUSED.get(op, NOT_BUILT)


def refused(op: str) -> Refused:
    return Refused("OperationNotEnabledException", reason(op), 400)


def sms_refusal() -> Refused:
    """For a pool setting that turns on text messages, which this machine does not send."""
    return Refused("OperationNotEnabledException", SMS, 400)


def srp_refusal() -> Refused:
    return feature(SRP)


def triggers_refusal() -> Refused:
    return Refused("InvalidParameterException", TRIGGERS, 400)
