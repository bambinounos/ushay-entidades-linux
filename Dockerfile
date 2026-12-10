FROM debian:bookworm-slim

ENV DEBIAN_FRONTEND=noninteractive \
    TZ=America/Guayaquil

# Instalar utilidades base + repositorio oficial Sury PHP (Cloudflare CDN, PHP 5.6 sobre Debian 12 / OpenSSL 3)
RUN apt-get update && apt-get install -y --no-install-recommends \
        ca-certificates \
        curl \
        gosu \
        sqlite3 \
        tzdata \
    && ln -snf /usr/share/zoneinfo/$TZ /etc/localtime && echo $TZ > /etc/timezone \
    && curl -fsSLo /usr/share/keyrings/deb.sury.org-php.gpg https://packages.sury.org/php/apt.gpg \
    && echo "deb [signed-by=/usr/share/keyrings/deb.sury.org-php.gpg] https://packages.sury.org/php/ bookworm main" \
        > /etc/apt/sources.list.d/sury-php.list \
    && apt-get update && apt-get install -y --no-install-recommends \
        apache2 \
        libapache2-mod-php5.6 \
        php5.6-bz2 \
        php5.6-cli \
        php5.6-common \
        php5.6-curl \
        php5.6-gd \
        php5.6-intl \
        php5.6-mbstring \
        php5.6-mcrypt \
        php5.6-mysql \
        php5.6-soap \
        php5.6-sqlite3 \
        php5.6-ssh2 \
        php5.6-xml \
        php5.6-xmlrpc \
        php5.6-xsl \
        php5.6-zip \
    && rm -rf /var/lib/apt/lists/*

# Verificación en tiempo de compilación de TODAS las extensiones críticas del SERCOP
RUN php5.6 -r '\
    $req = array("bz2","curl","dom","exif","ftp","gd","gettext","iconv","json","mbstring","mcrypt","openssl","pdo_sqlite","SimpleXML","soap","sockets","sqlite3","ssh2","xml","xmlrpc","xsl","zip"); \
    $missing = array(); \
    foreach ($req as $ext) { if (!extension_loaded($ext)) $missing[] = $ext; } \
    if ($missing) { fwrite(STDERR, "Faltan extensiones PHP: " . implode(", ", $missing) . "\n"); exit(1); } \
    echo "Todas las extensiones PHP verificadas OK.\n";'

# Configurar Apache en puerto 6012 y PHP 5.6 con parámetros del SERCOP
RUN a2enmod rewrite headers && a2dissite 000-default
COPY docker/apache-mfc.conf /etc/apache2/sites-available/mfc.conf
COPY docker/php-mfc.ini /etc/php/5.6/apache2/conf.d/99-mfc.ini
COPY docker/php-mfc.ini /etc/php/5.6/cli/conf.d/99-mfc.ini
RUN echo "Listen 6012" > /etc/apache2/ports.conf \
    && a2ensite mfc.conf

# Copiar árbol htdocs previamente extraído y parcheado desde build/htdocs
COPY build/htdocs /var/www/htdocs

# Separar datos semilla (DB SQLite, uploads, logs y catálogos XML) para volumen persistente /data
RUN mkdir -p /opt/mfc-seed \
    && mv /var/www/htdocs/mfc-cliente/app/db /opt/mfc-seed/db \
    && mv /var/www/htdocs/mfc-cliente/web/uploads /opt/mfc-seed/uploads \
    && mv /var/www/htdocs/mfc-cliente/app/logs /opt/mfc-seed/logs \
    && mv /var/www/htdocs/mfc-cliente/src/Incop/Mfc/xml /opt/mfc-seed/xml \
    && mkdir -p /var/www/htdocs/mfc-cliente/app/cache \
    && chown -R www-data:www-data /var/www/htdocs /opt/mfc-seed

COPY docker/entrypoint.sh /usr/local/bin/entrypoint.sh
RUN chmod +x /usr/local/bin/entrypoint.sh

EXPOSE 6012
VOLUME ["/data"]

ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["apache2ctl", "-D", "FOREGROUND"]
