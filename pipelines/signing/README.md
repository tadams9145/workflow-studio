# The public half of the image-signing key

Lane 8B · SE-06, `07-INFRASTRUCTURE.md` section 10 · written on paper: no key exists yet, so none is here

The pipeline signs each image with a key that lives in a key vault of its own and is used there: the signer asks the vault to sign and receives a signature, and the private half is never read, downloaded or kept on an agent. This folder holds the **public half** only, so that every deployment checks against the same key.

## The rule

- A public key is a file here named `<date>.pub`. Every file that matches `pipelines/signing/*.pub` is tried when an image is checked, because an image signed with an older key may still be deployed.
- **Never delete the old file when a new key is made.** Commit the new public half beside it. An old file leaves only when no image signed with it can be deployed again.
- Only public halves are committed. No file here may hold a private key, a password or a token, and the gate's secret scan refuses one.
- With no `.pub` file here the pipeline refuses to deploy anything: there is nothing to check a signature against. That is the intended failure until the first key is committed.

## Making the first key, and getting its public half

1. The platform team names a resource group for the pipeline's own resources, apart from every environment. Confirm ownership before creating a key.
2. An administrator runs `deploy/platform/pipeline-signing.bicep` there. It makes a vault that holds nothing else, with purge protection, and an elliptic-curve key that can sign and verify and cannot be exported. Only the identity behind development's service connection may use it.
3. The operator asks the signer for the key's public half, at the keyboard, and commits it here as `<date>.pub`: `cosign public-key --key azurekms://<<signing-vault>>.vault.azure.net/<<signing-key>>`. The vault's address and the key's name are variables of development's group, written nowhere in the repository.
4. The first build can then verify what it signed. Until step 3 it cannot, and the build job stops at its verify step.

## When the key moves

A key that cannot be read cannot be carried to another subscription. So when the platform team's group for the pipeline's own resources exists, a new key is made there and its public half is committed beside the old one. That is done before the first deployment to production (SE-09).

## Who can administer the vault

Record vault administrators by role in the private change record. Verify effective signing privileges before enabling a release.
