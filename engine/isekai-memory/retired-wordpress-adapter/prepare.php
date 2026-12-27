<?php
declare(strict_types=1);
require __DIR__.'/src/Generation.php';
if(PHP_SAPI!=='cli'||$argc!==2){fwrite(STDERR,"Usage: php prepare.php /absolute/staged/wordpress/root\n");exit(2);}
echo json_encode(['adapter'=>'tensekai-wordpress','contract'=>1,'generation'=>\Tensekai\WordPress\Generation::fingerprint($argv[1]),'iseKaiCertified'=>false],JSON_THROW_ON_ERROR|JSON_PRETTY_PRINT),"\n";
