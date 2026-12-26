<?php
declare(strict_types=1);

namespace Tensekai\Tooling;

/**
 * Structural discovery only: reading a supported shape neither executes
 * bootstrap nor qualifies its effects for a neutral snapshot.
 */
final class EntrypointInspector
{
    public const MAX_BYTES = 131072;

    private int $at = 0;
    private mixed $neutralState = null;
    private int $literalNodes = 0;
    private function __construct(private readonly array $tokens) {}

    /** @return 'classic'|'combined-candidate'|'split-candidate' */
    public static function inspect(string $source): string
    {
        return self::fromSource($source)?->entrypoint(false) ?? 'classic';
    }

    /** Official snapshot declaration, separate from legacy neutral plans.
     * A positive result permits attempting bootstrap, never request replay. */
    public static function inspectSnapshot(string $source): string
    {
        return self::fromSource($source)?->snapshotEntrypoint() ?? 'classic';
    }

    /**
     * Compile a narrow, side-effect-free bootstrap value as data. This is
     * not a PHP execution plan or authorization to run the request handler.
     *
     * @return null|array{schema:int,shape:string,state:mixed}
     */
    public static function neutralPlan(string $source): ?array
    {
        $parser = self::fromSource($source);
        if ($parser === null || ($shape = $parser->entrypoint(true)) === 'classic') {
            return null;
        }
        return ['schema'=>1, 'shape'=>$shape, 'state'=>$parser->neutralState];
    }

    private static function fromSource(string $source): ?self
    {
        if (strlen($source) > self::MAX_BYTES || !function_exists('token_get_all')) {
            return null;
        }
        try {
            $tokens = token_get_all($source, TOKEN_PARSE);
        } catch (\ParseError) {
            return null;
        }
        $tokens = array_values(array_filter($tokens, static fn ($t) =>
            !is_array($t) || !in_array($t[0], [T_WHITESPACE,T_COMMENT,T_DOC_COMMENT], true)));
        return new self($tokens);
    }

    private function take(int|string $expected, ?string $text = null): bool
    {
        $token = $this->tokens[$this->at] ?? null;
        $matches = is_int($expected)
            ? is_array($token) && $token[0] === $expected && ($text === null || $token[1] === $text)
            : $token === $expected;
        $this->at += (int) $matches;
        return $matches;
    }

    private function runtimeCall(string $method): bool
    {
        return $this->take(T_NAME_FULLY_QUALIFIED, '\Tensekai\Runtime')
            && $this->take(T_DOUBLE_COLON) && $this->take(T_STRING, $method)
            && $this->take('(');
    }

    /** TOKEN_PARSE checked syntax; only punctuation tokens can close this body. */
    private function balanced(string $open, string $close): bool
    {
        if (!$this->take($open)) {
            return false;
        }
        $depth = 1;
        while ($this->at < count($this->tokens)) {
            $token = $this->tokens[$this->at++];
            if ($token === $open || ($open === '{' && is_array($token)
                && in_array($token[0], [T_CURLY_OPEN, T_DOLLAR_OPEN_CURLY_BRACES], true))) {
                ++$depth;
            } elseif ($token === $close && --$depth === 0) {
                return true;
            }
        }
        return false;
    }

    private function closure(?string $capture = null): bool
    {
        if (!$this->take(T_STATIC) || !$this->take(T_FUNCTION) || !$this->balanced('(', ')')) {
            return false;
        }
        if ($capture !== null && !($this->take(T_USE) && $this->take('(')
            && $this->take(T_VARIABLE, $capture) && $this->take(')'))) {
            return false;
        }
        // Keep the first accepted contract deliberately narrow. Unknown
        // types, wrappers, imports and includes are not guessed.
        if ($this->take(':') && !($this->take(T_ARRAY) || $this->take(T_STRING, 'object'))) {
            return false;
        }
        return $this->balanced('{', '}');
    }

    private function bootstrap(bool $neutral): bool
    {
        if (!$neutral) {
            return $this->closure();
        }
        if (!($this->take(T_STATIC) && $this->take(T_FUNCTION)
            && $this->take('(') && $this->take(')'))) {
            return false;
        }
        $typed = $this->take(':');
        if (($typed && !$this->take(T_ARRAY)) || !$this->take('{') || !$this->take(T_RETURN)) {
            return false;
        }
        [$ok, $value] = $this->literal(0);
        if (!$ok || ($typed && !is_array($value)) || !$this->take(';') || !$this->take('}')) {
            return false;
        }
        $this->neutralState = $value;
        return true;
    }

    /** Only explicitly supported PHP literals with exact interchange semantics. */
    private function literal(int $depth): array
    {
        if ($depth > 6 || ++$this->literalNodes > 128) {
            return [false, null];
        }
        if ($this->take('[')) {
            $items = [];
            if ($this->take(']')) {
                return [true, $items];
            }
            do {
                [$ok, $item] = $this->literal($depth + 1);
                if (!$ok) {
                    return [false, null];
                }
                $items[] = $item;
                if ($this->take(']')) {
                    return [true, $items];
                }
                if (!$this->take(',')) {
                    return [false, null];
                }
            } while (!$this->take(']'));
            return [true, $items];
        }
        $token = $this->tokens[$this->at] ?? null;
        if (!is_array($token)) {
            return [false, null];
        }
        [$kind, $raw] = $token;
        if ($kind === T_STRING && in_array($raw, ['null','true','false'], true)) {
            ++$this->at;
            return [true, match ($raw) {'null'=>null, 'true'=>true, 'false'=>false}];
        }
        if ($kind === T_LNUMBER && strlen($raw) <= 9
            && strspn($raw, '0123456789') === strlen($raw)
            && ($raw === '0' || $raw[0] !== '0')) {
            ++$this->at;
            return [true, (int) $raw];
        }
        // Avoid quoting, escape, interpolation and encoding ambiguities.
        if ($kind === T_CONSTANT_ENCAPSED_STRING && strlen($raw) <= 258
            && str_starts_with($raw,"'") && str_ends_with($raw,"'")) {
            $value = substr($raw, 1, -1);
            for ($i = 0, $len = strlen($value); $i < $len; ++$i) {
                $byte = ord($value[$i]);
                if ($byte < 32 || $byte > 126 || $byte === 39 || $byte === 92) {
                    return [false, null];
                }
            }
            ++$this->at;
            return [true, $value];
        }
        return [false, null];
    }

    // Accept the documented Composer front controller. Arbitrary code
    // before the guard is intentionally not a snapshot candidate.
    private function snapshotEntrypoint(): string
    {
        if (!$this->take(T_OPEN_TAG)) return 'classic';
        if ($this->take(T_DECLARE) && !($this->take('(') && $this->take(T_STRING,'strict_types')
            && $this->take('=') && $this->take(T_LNUMBER,'1') && $this->take(')') && $this->take(';'))) return 'classic';
        $aliases=[];$values=[];$loaded=false;
        while ($this->at < count($this->tokens)) {
            $start=$this->at;
            if ($this->take(T_USE)) {
                $token=$this->tokens[$this->at++]??null;
                if (!is_array($token)||!in_array($token[0],[T_NAME_QUALIFIED,T_NAME_FULLY_QUALIFIED],true)) return 'classic';
                $name=ltrim($token[1],'\\');$alias=substr($name,strrpos($name,'\\')+1);
                if ($this->take(T_AS)) {
                    $a=$this->tokens[$this->at++]??null;
                    if (!is_array($a)||$a[0]!==T_STRING) return 'classic';
                    $alias=$a[1];
                }
                if (!$this->take(';')||isset($aliases[$alias])) return 'classic';
                $aliases[$alias]=$name;continue;
            }
            if ($this->take(T_REQUIRE)||$this->take(T_REQUIRE_ONCE)) {
                if ($loaded||!$this->composerAutoload($values)||!$this->take(';')) return 'classic';
                $loaded=true;continue;
            }
            $token=$this->tokens[$this->at]??null;
            if (is_array($token)&&$token[0]===T_VARIABLE) {
                ++$this->at;$name=$token[1];
                if (isset($values[$name])||!$this->take('=')) return 'classic';
                if ($this->snapshotCallable()) $values[$name]='callable';
                elseif ($this->take(T_STRING,'null')) $values[$name]='null';
                elseif ($this->snapshotRoot()) $values[$name]='root';
                else return 'classic';
                if (!$this->take(';')) return 'classic';
                continue;
            }
            if (!$this->take(T_IF)||!$loaded||!$this->take('(')) return 'classic';
            $class=$this->tokens[$this->at++]??null;
            if (!is_array($class)||!in_array($class[0],[T_NAME_FULLY_QUALIFIED,T_STRING],true)) return 'classic';
            $fq=$class[0]===T_NAME_FULLY_QUALIFIED?ltrim($class[1],'\\'):($aliases[$class[1]]??'');
            $kind=match($fq){
                'Tensekai\\Adapters\\Laravel\\Laravel'=>'laravel',
                'Tensekai\\Adapters\\Symfony\\Symfony'=>'symfony',
                'Tensekai\\Adapters\\Php\\Php'=>'php',
                default=>'classic',
            };
            if ($kind==='classic'||!$this->take(T_DOUBLE_COLON)||!$this->take(T_STRING,'serve')||!$this->take('(')) return 'classic';
            if (!$this->snapshotArgument($values,false)) return 'classic';
            if ($kind==='php') {
                // The framework-free Maseki deliberately separates the
                // neutral factory from the actual request handler.
                if (!$this->take(',') || !$this->snapshotArgument($values,false)) return 'classic';
                if ($this->take(',')&&!$this->snapshotArgument($values,true)) return 'classic';
            } else if ($this->take(',')) {
                if (!$this->snapshotArgument($values,true)) return 'classic';
                if ($kind==='symfony'&&$this->take(',')&&!$this->snapshotArgument($values,true)) return 'classic';
            }
            if (!$this->take(')')||!$this->take(')')) return 'classic';
            $block=$this->take('{');
            if (!$this->take(T_RETURN)||!$this->take(';')||($block&&!$this->take('}'))) return 'classic';
            return $kind;
        }
        return 'classic';
    }

    private function snapshotRoot(): bool
    {
        $at=$this->at;
        if ($this->take(T_STRING,'dirname')&&$this->take('(')&&$this->take(T_DIR)&&$this->take(')')) return true;
        $this->at=$at;
        return false;
    }

    private function composerAutoload(array $values): bool
    {
        $at=$this->at;
        if ($this->snapshotRoot()&&$this->take('.')&&$this->take(T_CONSTANT_ENCAPSED_STRING,"'/vendor/autoload.php'")) return true;
        $this->at=$at;
        if ($this->take(T_DIR)&&$this->take('.')&&$this->take(T_CONSTANT_ENCAPSED_STRING,"'/../vendor/autoload.php'")) return true;
        $this->at=$at;
        $t=$this->tokens[$this->at]??null;
        if (is_array($t)&&$t[0]===T_VARIABLE&&($values[$t[1]]??null)==='root') {
            ++$this->at;return $this->take('.')&&$this->take(T_CONSTANT_ENCAPSED_STRING,"'/vendor/autoload.php'");
        }
        return false;
    }

    private function snapshotCallable(): bool
    {
        $at=$this->at;
        $this->take(T_STATIC);
        if ($this->take(T_FUNCTION)) {
            if (!$this->balanced('(',')')) {$this->at=$at;return false;}
            if ($this->take(T_USE)&&!$this->balanced('(',')')) {$this->at=$at;return false;}
            if (!$this->snapshotReturnType()) {$this->at=$at;return false;}
            if ($this->balanced('{','}')) return true;
            $this->at=$at;return false;
        }
        if ($this->take(T_FN)&&$this->balanced('(',')')&&$this->snapshotReturnType()&&$this->take(T_DOUBLE_ARROW)) {
            // A closure's expression is deferred; track nested punctuation.
            // Stop before the enclosing argument or assignment delimiter.
            $depth=0;$start=$this->at;
            while ($this->at<count($this->tokens)) {
                $t=$this->tokens[$this->at];
                if ($depth===0&&in_array($t,[',',')',';'],true)) break;
                if (in_array($t,['(','[','{'],true)) ++$depth;
                elseif (in_array($t,[')',']','}'],true)) --$depth;
                if ($depth<0) {$this->at=$at;return false;}
                ++$this->at;
            }
            if ($this->at>$start&&$depth===0) return true;
        }
        $this->at=$at;return false;
    }

    // Typed SDK callbacks are still deferred; accepting a bounded type name
    // never evaluates a class, expression or request handler. PHP's tokenizer
    // has already rejected syntactically invalid declarations.
    private function snapshotReturnType(): bool
    {
        if (!$this->take(':')) return true;
        $this->take('?');
        for ($i=0;$i<16;$i++) {
            $token=$this->tokens[$this->at++]??null;
            if (!is_array($token)||!in_array($token[0],[T_STRING,T_NAME_QUALIFIED,T_NAME_FULLY_QUALIFIED,T_NAME_RELATIVE,T_ARRAY,T_CALLABLE,T_STATIC],true)) return false;
            if (!$this->take('|')) return true;
        }
        return false;
    }

    private function snapshotArgument(array $values,bool $optional): bool
    {
        if ($this->snapshotCallable()) return true;
        if ($optional&&$this->take(T_STRING,'null')) return true;
        $t=$this->tokens[$this->at]??null;
        if (!is_array($t)||$t[0]!==T_VARIABLE) return false;
        $kind=$values[$t[1]]??null;
        if ($kind!=='callable'&&!($optional&&$kind==='null')) return false;
        ++$this->at;return true;
    }

    private function entrypoint(bool $neutral): string
    {
        if (!$this->take(T_OPEN_TAG)) {
            return 'classic';
        }
        if ($this->take(T_DECLARE) && !($this->take('(') && $this->take(T_STRING, 'strict_types')
            && $this->take('=') && $this->take(T_LNUMBER, '1') && $this->take(')') && $this->take(';'))) {
            return 'classic';
        }

        $token = $this->tokens[$this->at] ?? null;
        if (is_array($token) && $token[0] === T_VARIABLE) {
            $capture = $token[1];
            ++$this->at;
            return $this->take('=') && $this->runtimeCall('runOnce') && $this->bootstrap($neutral)
                && $this->take(')') && $this->take(';') && $this->runtimeCall('request')
                && $this->closure($capture) && $this->take(')') && $this->take(';')
                && $this->at === count($this->tokens) ? 'split-candidate' : 'classic';
        }

        return $this->runtimeCall('run') && $this->bootstrap($neutral) && $this->take(',')
            && $this->closure() && $this->take(')') && $this->take(';')
            && $this->at === count($this->tokens) ? 'combined-candidate' : 'classic';
    }
}
