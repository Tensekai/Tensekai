<?php
declare(strict_types=1);

use Illuminate\Foundation\Application;
use Illuminate\Http\Request;
use Laravel\Octane\Contracts\Client;
use Laravel\Octane\OctaneResponse;
use Laravel\Octane\RequestContext;

if (getenv('GITHUB_ACTIONS') !== 'true' || getenv('TENSEI_LARAVEL_OCTANE_PROBE') !== '1') {
    throw new RuntimeException('CI fixture only');
}

final class TenseiOctaneProbeClient implements Client
{
    public function marshalRequest(RequestContext $context): array
    {
        $request = $context->data['request'] ?? null;
        if (!$request instanceof Request) {
            throw new LogicException('Missing Illuminate request');
        }
        unset($context->data['request']);
        return [$request, $context];
    }

    public function respond(RequestContext $context, OctaneResponse $response): void
    {
        $body = $response->response->getContent();
        if (!is_string($body)) {
            throw new RuntimeException('Streaming unsupported by the probe');
        }
        $headers = [];
        foreach ($response->response->headers->all() as $name => $values) {
            foreach ($values as $value) {
                $headers[] = [$name, $value];
            }
        }
        $context->data['result'] = [
            $response->response->getStatusCode(),
            $headers,
            ($response->outputBuffer ?? '').$body,
        ];
    }

    public function error(Throwable $e, Application $app, Request $request, RequestContext $context): void
    {
        $context->data['error'] = $e;
    }
}
