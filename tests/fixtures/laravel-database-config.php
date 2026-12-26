<?php
declare(strict_types=1);

// Disposable benchmark only. The app does not use persistent PDO handles.
return [
    'default'=>getenv('TENSEKAI_FIXTURE_DB_ENGINE')==='postgres'?'pgsql':'mysql',
    'connections'=>[
        'pgsql'=>[
            'driver'=>'pgsql',
            'host'=>'127.0.0.1','port'=>15432,
            'database'=>'tensekai_ci','username'=>'tensekai_ci',
            'password'=>'tensekai-runtime-ci-test-only',
            'charset'=>'utf8','prefix'=>'','search_path'=>'public','sslmode'=>'disable',
            'options'=>[
                PDO::ATTR_PERSISTENT=>false,
                PDO::ATTR_EMULATE_PREPARES=>false,
                PDO::ATTR_STRINGIFY_FETCHES=>false,
                PDO::ATTR_TIMEOUT=>5,
            ],
        ],
        'mysql'=>[
            'driver'=>'mysql',
            'host'=>'127.0.0.1','port'=>13306,
            'database'=>'tensekai_ci','username'=>'tensekai_ci',
            'password'=>'tensekai-runtime-ci-test-only',
            'unix_socket'=>'','charset'=>'utf8mb4','collation'=>'utf8mb4_unicode_ci',
            'prefix'=>'','strict'=>true,
            'use_db_after_connecting'=>getenv('TENSEKAI_FIXTURE_SKIP_REDUNDANT_USE')!=='1',
            'options'=>[
                PDO::ATTR_PERSISTENT=>false,
                PDO::ATTR_EMULATE_PREPARES=>false,
                PDO::ATTR_STRINGIFY_FETCHES=>false,
            ],
        ],
    ],
];
