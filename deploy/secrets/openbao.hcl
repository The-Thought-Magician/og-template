# Kept on disk, sealed at every start, see docs/operations.md.
storage "raft" {
  path    = "/openbao/file"
  node_id = "og"
}

listener "tcp" {
  address     = "0.0.0.0:8200"
  tls_disable = true
}

api_addr      = "http://127.0.0.1:8200"
cluster_addr  = "http://127.0.0.1:8201"
# The app's token lasts a year, see docs/operations.md.
max_lease_ttl = "8760h"
