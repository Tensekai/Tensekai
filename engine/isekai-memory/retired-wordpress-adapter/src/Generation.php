<?php
declare(strict_types=1);
namespace Tensekai\WordPress;

/** Offline deployment fingerprint. Never execute or edit WordPress core. */
final class Generation
{
    public static function fingerprint(string $root): string
    {
        $root=realpath($root);
        if($root===false || !is_file($root.'/wp-load.php') || !is_file($root.'/wp-config.php'))throw new \RuntimeException('Expected explicit WordPress root/config');
        if(is_link($root.'/wp-content'))throw new \RuntimeException('Symlinked content root');
        $files=[];
        $add=static function(string $p)use(&$files,$root):void{
            if(is_link($p)||!is_file($p)||!is_readable($p))throw new \RuntimeException('Unsupported release file');
            if(!str_starts_with($p,$root.'/'))throw new \RuntimeException('Release path escaped root');
            $digest=hash_file('sha256',$p);
            if($digest===false)throw new \RuntimeException('Release hash failed');
            $files[substr($p,strlen($root)+1)]=$digest;
            if(count($files)>100000)throw new \RuntimeException('Release file limit');
        };
        foreach(new \DirectoryIterator($root) as $f){
            if($f->isDot())continue;
            if(str_ends_with($f->getFilename(),'.php'))$add($f->getPathname());
        }
        foreach(['wp-admin','wp-includes','wp-content/plugins','wp-content/mu-plugins','wp-content/themes','wp-content/languages'] as $rel){
            $dir=$root.'/'.$rel;
            if(is_link($dir))throw new \RuntimeException('Symlinked release directory');
            if(!is_dir($dir))continue;
            $it=new \RecursiveIteratorIterator(new \RecursiveDirectoryIterator($dir,\FilesystemIterator::SKIP_DOTS),\RecursiveIteratorIterator::SELF_FIRST);
            foreach($it as $f){
                if($f->isLink())throw new \RuntimeException('Symlinked release member');
                if($f->isFile())$add($f->getPathname());
            }
        }
        if(is_dir($root.'/wp-content')){
            foreach(new \DirectoryIterator($root.'/wp-content') as $f){
                if(!$f->isDot() && str_ends_with($f->getFilename(),'.php'))$add($f->getPathname());
            }
        }
        ksort($files,SORT_STRING);
        return hash('sha256',json_encode($files,JSON_THROW_ON_ERROR));
    }

    public static function verify(string $root,string $expected): bool
    {
        return preg_match('/\A[a-f0-9]{64}\z/D',$expected)===1 && hash_equals($expected,self::fingerprint($root));
    }
}
