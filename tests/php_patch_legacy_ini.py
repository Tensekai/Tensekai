"""Verify exact bundled legacy OPcache for same-minor PHP benchmark arms."""
import hashlib,json,subprocess
def locked_ini(runtime,version,ini):
    manifest=json.loads((runtime/'release-manifest.json').read_text())
    module=runtime/'opcache.so'
    legacy=tuple(map(int,version.split('.')[:2]))<(8,5)
    if legacy:
        assert module.is_file() and not module.is_symlink()
        assert hashlib.sha256(module.read_bytes()).hexdigest()==manifest['files']['opcache.so']['sha256']
        load=['-d','zend_extension='+str(module)]
        ini='zend_extension='+json.dumps(str(module))+'\n'+ini
    else:
        assert not module.exists() and 'opcache.so' not in manifest['files']
        load=[]
    subprocess.run([str(runtime/'php-cli'),'-n',*load,'-d','opcache.enable_cli=1','-d','opcache.jit=tracing','-d','opcache.jit_buffer_size=128M','-r','exit(extension_loaded("Zend OPcache") && function_exists("opcache_get_status") && (opcache_get_status(false)["jit"]["enabled"]??false) ? 0 : 1);'],check=True,timeout=30)
    return ini
