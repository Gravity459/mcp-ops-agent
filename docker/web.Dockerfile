# The "customer site": PHP 8.3 on Apache, with the MySQL PDO driver.
FROM php:8.3-apache
RUN docker-php-ext-install pdo_mysql
