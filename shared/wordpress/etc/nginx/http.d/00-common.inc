# General settings for both WordPress and ownCloud
location = /favicon.ico {
    log_not_found off;
    access_log off;
}

location = /robots.txt {
    allow all;
    log_not_found off;
    access_log off;
}

# Performance: Cache static assets
location ~* \.(js|css|png|jpg|jpeg|gif|ico|svg)$ {
    expires max;
    log_not_found off;
    access_log off;
}

# Keystone OIDC discovery document (ADR-012 Phase 4). Exact-path exception:
# only this single URL is allowed past the dotfile deny rule; every other
# dot-prefixed path stays blocked below.
location = /wenisch-tech/keystone-oidc/.well-known/openid-configuration {
    try_files $uri /index.php?$args;
}

# Security: Deny hidden files (like .env or .git)
location ~ /\. {
    deny all;
}
