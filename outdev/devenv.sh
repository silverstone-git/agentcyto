# source ~/cyto/outstagram-workspace/.devmcp/devenv.sh : the same folder-scoped credentials for a human shell
# (nothing is written to ~/). DB URLs, GCP key and git identity come from .devmcp only.
D="$HOME/cyto/outstagram-workspace/.devmcp"
set -a; . "$D/secrets/outdev.env"; set +a
unset OUTDEV_OAUTH_CLIENT_SECRET OUTDEV_SIGNING_KEY
export PGSSLROOTCERT="$D/secrets/root.crt"
export CLOUDSDK_CONFIG="$D/gcloud/config" CLOUDSDK_CORE_PROJECT=top-athlete-472606-v4
export CLOUDSDK_AUTH_CREDENTIAL_FILE_OVERRIDE="$D/gcloud/gcp-sa.json" GOOGLE_APPLICATION_CREDENTIALS="$D/gcloud/gcp-sa.json"
# git: each repo already has a repo-local core.sshCommand (its own deploy key) and include.path=$D/gitconfig
echo "outdev env loaded: POSTGRES_URL(_STAGING), gcloud SA outdev-mcp, per-repo git deploy keys"
