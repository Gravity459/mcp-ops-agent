<?php
// Home page of the "customer site". Proves PHP can reach MySQL.
$dsn = sprintf('mysql:host=%s;dbname=%s', getenv('DB_HOST'), getenv('DB_NAME'));

try {
    $pdo = new PDO($dsn, getenv('DB_USER'), getenv('DB_PASSWORD'), [
        PDO::ATTR_ERRMODE => PDO::ERRMODE_EXCEPTION,
        PDO::ATTR_TIMEOUT => 3,
    ]);
    $now = $pdo->query('SELECT NOW()')->fetchColumn();
    echo "Shop is up. Database time: " . htmlspecialchars($now);
} catch (PDOException $e) {
    // A DB outage returns 500, so it shows up in the error rate (step 2).
    http_response_code(500);
    error_log('DB connection failed: ' . $e->getMessage());
    echo "Database error";
}
