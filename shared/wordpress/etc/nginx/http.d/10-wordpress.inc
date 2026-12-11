# configuration file for WordPress
location / {
    try_files $uri $uri/ /index.php?$args;
}

# Block PHP execution in uploads (ADR-012 Phase 4 hardening): uploads must
# never run code. The only .php files present are plugin-written stubs
# ("Silence is golden"), which have no purpose when requested.
location ~* /wp-content/uploads/.*\.php$ {
    deny all;
}

<<<<<<< HEAD
=======
# Block XML-RPC (ADR-012 hardening): no approved integration requires it.
# WordPress mobile apps, Jetpack, remote publishing, pingbacks all unused.
# If a future integration needs it, re-enable with owner approval and document why.
location = /xmlrpc.php {
    deny all;
}

# Request-size limits (ADR-012 hardening). The global limit stays at 768 MB
# (nginx.conf) so media and plugin/theme uploads are unaffected. The OIDC
# token exchange never carries a large body (client_secret + code, a few KB
# at most), so it gets a much smaller cap; anything larger is rejected with
# 413 before PHP runs.
#
# /wp-login.php is deliberately NOT given its own location block: it is a real
# file in the docroot, so an exact-match block would change how WordPress
# resolves it and risk breaking the login flow that Keystone OIDC depends on.
# It inherits the global 768 MB limit.
location = /wenisch-tech/keystone-oidc/oauth/token {
    client_max_body_size 64K;
    try_files $uri /index.php?$args;
}

>>>>>>> dev/adr-012-wordpress-oidc-mariadb
# Handle all WordPress PHP files
location ~ \.php$ {
    try_files $uri =404;
    fastcgi_split_path_info ^(.+\.php)(/.+)$;
    fastcgi_pass 127.0.0.1:9000;
    fastcgi_index index.php;
    include fastcgi_params;
    fastcgi_param SCRIPT_FILENAME $document_root$fastcgi_script_name;
    fastcgi_param PATH_INFO $fastcgi_path_info;
    fastcgi_buffering off;

    # Add the timeout
    fastcgi_read_timeout 300;
}