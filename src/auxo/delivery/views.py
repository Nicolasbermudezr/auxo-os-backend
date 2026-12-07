from __future__ import annotations

from typing import Any
from uuid import UUID

from django.db.models import QuerySet
from rest_framework import status
from rest_framework.exceptions import ValidationError
from rest_framework.generics import ListAPIView
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from auxo.access import policy
from auxo.access.permissions import grants_for, require
from auxo.access.roles import Perm, ScopeType
from auxo.core.concurrency import etag, expected_version
from auxo.core.errors import NotFound
from auxo.core.http import client_ip
from auxo.delivery import services
from auxo.delivery.models import Client, Feature, FeatureStatusChange, Project, Task
from auxo.delivery.serializers import (
    ClientIn,
    ClientOut,
    FeatureIn,
    FeatureOut,
    FeaturePatch,
    MemberOut,
    ProjectIn,
    ProjectOut,
    ProjectPatch,
    StatusChangeOut,
    TaskImportIn,
    TaskIn,
    TaskMoveIn,
    TaskOut,
    TaskPatch,
    TimeLogIn,
    TimeLogOut,
    TransitionIn,
)
from auxo.identity.authentication import request_user


def _uuid_param(request: Request, name: str) -> UUID | None:
    raw = request.query_params.get(name)
    if not raw:
        return None
    try:
        return UUID(raw)
    except ValueError as exc:
        raise ValidationError({name: "Identificador inválido."}) from exc


def _with_etag(data: Any, version: int, http_status: int = status.HTTP_200_OK) -> Response:
    response = Response(data, status=http_status)
    response["ETag"] = etag(version)
    return response


def _visible_project(request: Request, project_id: UUID) -> Project:
    project = services.visible_projects(grants_for(request)).select_related("client", "leader").filter(id=project_id)
    found = project.first()
    if found is None:
        raise NotFound()
    return found


def _visible_feature(request: Request, feature_id: UUID) -> Feature:
    feature = Feature.objects.select_related("project", "owner").filter(id=feature_id).first()
    if feature is None or not policy.authorize(
        grants_for(request), Perm.PROJECT_VIEW, services.feature_resource(feature)
    ):
        raise NotFound()
    return feature


# --- Clientes -----------------------------------------------------------------------------------


class ClientListCreateView(ListAPIView[Client]):
    serializer_class = ClientOut

    def get_permissions(self):  # type: ignore[no-untyped-def]
        perm = Perm.CLIENT_MANAGE if self.request.method == "POST" else Perm.CLIENT_VIEW
        return [require(perm, any_scope=True)()]

    def get_queryset(self) -> QuerySet[Client]:
        allowed = policy.scope_ids(grants_for(self.request), Perm.CLIENT_VIEW, ScopeType.COMPANY)
        qs = Client.objects.all()
        if allowed is not None:
            qs = qs.filter(company_id__in=allowed)
        company = _uuid_param(self.request, "company_id")
        return qs.filter(company_id=company) if company else qs

    def post(self, request: Request) -> Response:
        data = ClientIn(data=request.data)
        data.is_valid(raise_exception=True)
        client = services.create_client(actor=request_user(request), **data.validated_data, ip=client_ip(request))
        return Response(ClientOut(client).data, status=status.HTTP_201_CREATED)


# --- Proyectos ----------------------------------------------------------------------------------


class ProjectListCreateView(ListAPIView[Project]):
    serializer_class = ProjectOut

    def get_permissions(self):  # type: ignore[no-untyped-def]
        perm = Perm.PROJECT_MANAGE if self.request.method == "POST" else Perm.PROJECT_VIEW
        return [require(perm, any_scope=True)()]

    def get_queryset(self) -> QuerySet[Project]:
        qs = services.visible_projects(grants_for(self.request)).select_related("client", "leader")
        params = self.request.query_params
        if company := _uuid_param(self.request, "company_id"):
            qs = qs.filter(company_id=company)
        if project_status := params.get("status"):
            qs = qs.filter(status=project_status)
        return qs

    def post(self, request: Request) -> Response:
        data = ProjectIn(data=request.data)
        data.is_valid(raise_exception=True)
        project = services.create_project(actor=request_user(request), **data.validated_data, ip=client_ip(request))
        return _with_etag(ProjectOut(project).data, project.version, status.HTTP_201_CREATED)


class ProjectDetailView(APIView):
    permission_classes = [require(Perm.PROJECT_VIEW, any_scope=True)]

    def get(self, request: Request, project_id: UUID) -> Response:
        project = _visible_project(request, project_id)
        data = dict(ProjectOut(project).data)
        data["can_manage"] = policy.authorize(
            grants_for(request), Perm.PROJECT_MANAGE, services.project_resource(project)
        )
        data["can_add_features"] = policy.authorize(
            grants_for(request), Perm.FEATURE_EDIT, services.project_resource(project)
        )
        return _with_etag(data, project.version)

    def patch(self, request: Request, project_id: UUID) -> Response:
        data = ProjectPatch(data=request.data)
        data.is_valid(raise_exception=True)
        project = services.update_project(
            actor=request_user(request),
            project_id=project_id,
            expected_version=expected_version(request),
            changes=dict(data.validated_data),
            ip=client_ip(request),
        )
        return _with_etag(ProjectOut(project).data, project.version)


# --- Funcionalidades ----------------------------------------------------------------------------


class ProjectFeaturesView(ListAPIView[Feature]):
    serializer_class = FeatureOut
    permission_classes = [require(Perm.PROJECT_VIEW, any_scope=True)]

    def get_queryset(self) -> QuerySet[Feature]:
        project = _visible_project(self.request, self.kwargs["project_id"])
        qs = Feature.objects.filter(project=project).select_related("project", "owner")
        if feature_status := self.request.query_params.get("status"):
            qs = qs.filter(status=feature_status)
        return qs

    def post(self, request: Request, project_id: UUID) -> Response:
        data = FeatureIn(data=request.data)
        data.is_valid(raise_exception=True)
        feature = services.create_feature(
            actor=request_user(request), project_id=project_id, **data.validated_data, ip=client_ip(request)
        )
        return _with_etag(FeatureOut(feature).data, feature.version, status.HTTP_201_CREATED)


class FeatureDetailView(APIView):
    permission_classes = [require(Perm.PROJECT_VIEW, any_scope=True)]

    def get(self, request: Request, feature_id: UUID) -> Response:
        feature = _visible_feature(request, feature_id)
        grants = grants_for(request)
        data = dict(FeatureOut(feature).data)
        data["can_edit"] = policy.authorize(grants, Perm.FEATURE_EDIT, services.feature_resource(feature))
        data["available_transitions"] = services.available_transitions(grants, feature)
        return _with_etag(data, feature.version)

    def patch(self, request: Request, feature_id: UUID) -> Response:
        data = FeaturePatch(data=request.data)
        data.is_valid(raise_exception=True)
        feature = services.update_feature(
            actor=request_user(request),
            feature_id=feature_id,
            expected_version=expected_version(request),
            changes=dict(data.validated_data),
            ip=client_ip(request),
        )
        return _with_etag(FeatureOut(feature).data, feature.version)


class FeatureTransitionView(APIView):
    permission_classes = [require(Perm.PROJECT_VIEW, any_scope=True)]

    def post(self, request: Request, feature_id: UUID) -> Response:
        data = TransitionIn(data=request.data)
        data.is_valid(raise_exception=True)
        feature = services.transition_feature(
            actor=request_user(request),
            feature_id=feature_id,
            expected_version=expected_version(request),
            to_status=data.validated_data["to"],
            note=data.validated_data["note"],
            ip=client_ip(request),
        )
        return _with_etag(FeatureOut(feature).data, feature.version)


class ProjectBoardFeaturesView(APIView):
    """Funcionalidades del proyecto con las transiciones que el usuario puede hacer (tablero por estado)."""

    permission_classes = [require(Perm.PROJECT_VIEW, any_scope=True)]

    def get(self, request: Request, project_id: UUID) -> Response:
        project = _visible_project(request, project_id)
        grants = grants_for(request)
        features = Feature.objects.filter(project=project).select_related("project", "owner").order_by("number")[:500]
        data = []
        for feature in features:
            row = dict(FeatureOut(feature).data)
            row["available_transitions"] = services.available_transitions(grants, feature)
            data.append(row)
        return Response({"features": data})


# --- Tareas (tablero Kanban) ----------------------------------------------------------------------


class ProjectTasksView(APIView):
    """GET: todo el tablero (tareas + personas asignables). POST: crea una tarea en «Por hacer»."""

    permission_classes = [require(Perm.PROJECT_VIEW, any_scope=True)]

    def get(self, request: Request, project_id: UUID) -> Response:
        project = _visible_project(request, project_id)
        tasks = (
            Task.objects.filter(project=project)
            .select_related("assignee", "feature")
            .order_by("status", "position", "number")[: services.MAX_TASKS_PER_PROJECT]
        )
        can_edit = project.status == Project.Status.ACTIVE and policy.authorize(
            grants_for(request), Perm.FEATURE_WORK, services.project_resource(project)
        )
        task_list = list(tasks)
        totals = services.logged_hours([t.id for t in task_list])
        return Response(
            {
                "tasks": TaskOut(task_list, many=True, context={"logged_hours": totals}).data,
                "members": MemberOut(services.project_members(project), many=True).data if can_edit else [],
                "can_edit": can_edit,
            }
        )

    def post(self, request: Request, project_id: UUID) -> Response:
        data = TaskIn(data=request.data)
        data.is_valid(raise_exception=True)
        task = services.create_task(
            actor=request_user(request), project_id=project_id, **data.validated_data, ip=client_ip(request)
        )
        return _with_etag(TaskOut(task).data, task.version, status.HTTP_201_CREATED)


class ProjectTaskImportView(APIView):
    """POST: lee tareas de una hoja (CSV o celdas pegadas). Sin `commit` devuelve la vista previa; con `commit`
    crea todas las tareas o ninguna."""

    permission_classes = [require(Perm.PROJECT_VIEW, any_scope=True)]

    def post(self, request: Request, project_id: UUID) -> Response:
        data = TaskImportIn(data=request.data)
        data.is_valid(raise_exception=True)
        commit = bool(data.validated_data["commit"])
        result = services.import_tasks(
            actor=request_user(request), project_id=project_id, **data.validated_data, ip=client_ip(request)
        )
        return Response(result, status=status.HTTP_201_CREATED if commit else status.HTTP_200_OK)


class TaskDetailView(APIView):
    permission_classes = [require(Perm.PROJECT_VIEW, any_scope=True)]

    def patch(self, request: Request, task_id: UUID) -> Response:
        data = TaskPatch(data=request.data)
        data.is_valid(raise_exception=True)
        task = services.update_task(
            actor=request_user(request),
            task_id=task_id,
            expected_version=expected_version(request),
            changes=dict(data.validated_data),
            ip=client_ip(request),
        )
        return _with_etag(_task_out(task), task.version)


def _task_out(task: Task) -> Any:
    return TaskOut(task, context={"logged_hours": services.logged_hours([task.id])}).data


class TaskTimeLogsView(APIView):
    """GET: horas reales registradas en la tarea. POST: registra horas propias (uso interno, no se facturan)."""

    permission_classes = [require(Perm.PROJECT_VIEW, any_scope=True)]

    def get(self, request: Request, task_id: UUID) -> Response:
        logs = services.task_time_logs(actor=request_user(request), task_id=task_id)
        return Response(TimeLogOut(logs, many=True).data)

    def post(self, request: Request, task_id: UUID) -> Response:
        data = TimeLogIn(data=request.data)
        data.is_valid(raise_exception=True)
        log = services.log_time(
            actor=request_user(request), task_id=task_id, **data.validated_data, ip=client_ip(request)
        )
        return Response(TimeLogOut(log).data, status=status.HTTP_201_CREATED)


class TimeLogDetailView(APIView):
    permission_classes = [require(Perm.PROJECT_VIEW, any_scope=True)]

    def delete(self, request: Request, log_id: UUID) -> Response:
        services.delete_time_log(actor=request_user(request), log_id=log_id, ip=client_ip(request))
        return Response(status=status.HTTP_204_NO_CONTENT)


class TaskMoveView(APIView):
    permission_classes = [require(Perm.PROJECT_VIEW, any_scope=True)]

    def post(self, request: Request, task_id: UUID) -> Response:
        data = TaskMoveIn(data=request.data)
        data.is_valid(raise_exception=True)
        task = services.move_task(
            actor=request_user(request),
            task_id=task_id,
            expected_version=expected_version(request),
            to_status=data.validated_data["status"],
            position=data.validated_data["position"],
            ip=client_ip(request),
        )
        return _with_etag(_task_out(task), task.version)


class FeatureHistoryView(APIView):
    permission_classes = [require(Perm.PROJECT_VIEW, any_scope=True)]

    def get(self, request: Request, feature_id: UUID) -> Response:
        feature = _visible_feature(request, feature_id)
        rows = FeatureStatusChange.objects.filter(feature=feature).select_related("actor").order_by("created_at")[:500]
        return Response(StatusChangeOut(rows, many=True).data)
