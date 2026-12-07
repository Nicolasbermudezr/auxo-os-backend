from django.http import HttpRequest, JsonResponse
from django.views.decorators.http import require_GET


@require_GET
def healthz(request: HttpRequest) -> JsonResponse:
    """Chequeo de vida para ECS. No revela versión, dependencias ni estado interno."""
    return JsonResponse({"status": "ok"})
