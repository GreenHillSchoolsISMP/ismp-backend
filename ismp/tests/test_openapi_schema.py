
import pytest
from rest_framework.test import APIClient


@pytest.mark.django_db
def test_openapi_schema_contains_incident_submission_endpoint():

    client = APIClient()

    response = client.get(
        "/schema/",
        HTTP_ACCEPT="application/json",
    )

    assert response.status_code == 200

    schema = response.json()

    assert "/api/v1/incidents/" in schema["paths"]

    assert "post" in schema["paths"]["/api/v1/incidents/"]


@pytest.mark.django_db
def test_openapi_schema_documents_help_and_department_subcategory_endpoints():
    response = APIClient().get(
        "/schema/",
        HTTP_ACCEPT="application/json",
    )

    assert response.status_code == 200

    paths = response.json()["paths"]

    assert "/api/v1/help/" in paths
    assert "/api/v1/help/{key}/" in paths
    assert "/api/v1/departments/{id}/subcategories/" in paths


@pytest.mark.django_db
def test_openapi_schema_groups_endpoints_by_resource():
    response = APIClient().get(
        "/schema/",
        HTTP_ACCEPT="application/json",
    )

    assert response.status_code == 200

    schema = response.json()
    expected_tags = [
        "Categories",
        "Incident Subcategories",
        "Departments",
        "Incidents",
        "Notifications",
        "Profile",
        "Services",
        "Service Subcategories",
        "Campuses",
        "FAQs",
        "Settings",
        "Tickets",
    ]

    assert [tag["name"] for tag in schema["tags"]] == expected_tags
    assert {
        tag
        for path, operations in schema["paths"].items()
        if path.startswith("/api/v1/")
        for operation in operations.values()
        if isinstance(operation, dict) and "operationId" in operation
        for tag in operation.get("tags", [])
    } == set(expected_tags)


@pytest.mark.django_db
def test_openapi_schema_documents_incident_request_body():

    client = APIClient()

    response = client.get(
        "/schema/",
        HTTP_ACCEPT="application/json",
    )

    assert response.status_code == 200

    schema = response.json()

    incident_endpoint = schema["paths"]["/api/v1/incidents/"]["post"]

    assert "requestBody" in incident_endpoint


@pytest.mark.django_db
def test_openapi_schema_documents_incident_response():

    client = APIClient()

    response = client.get(
        "/schema/",
        HTTP_ACCEPT="application/json",
    )

    assert response.status_code == 200

    schema = response.json()

    incident_endpoint = schema["paths"]["/api/v1/incidents/"]["post"]

    assert "201" in incident_endpoint["responses"]


@pytest.mark.django_db
def test_openapi_schema_incident_response_uses_incident_schema():

    client = APIClient()

    response = client.get(
        "/schema/",
        HTTP_ACCEPT="application/json",
    )

    assert response.status_code == 200

    schema = response.json()

    incident_endpoint = schema["paths"]["/api/v1/incidents/"]["post"]

    response_schema = incident_endpoint["responses"]["201"]["content"][
        "application/json"
    ]["schema"]

    assert "$ref" in response_schema

    assert response_schema["$ref"] == "#/components/schemas/Incident"


@pytest.mark.django_db
def test_openapi_schema_documents_category_response():

    client = APIClient()

    response = client.get(
        "/schema/",
        HTTP_ACCEPT="application/json",
    )

    assert response.status_code == 200

    schema = response.json()

    category_endpoint = schema["paths"]["/api/v1/categories/"]["get"]

    assert "200" in category_endpoint["responses"]

    response_schema = category_endpoint["responses"]["200"]["content"][
        "application/json"
    ]["schema"]

    assert "$ref" in response_schema["items"]

    assert response_schema["items"]["$ref"] == "#/components/schemas/Category"


@pytest.mark.django_db
def test_openapi_schema_documents_category_write_operations():
    response = APIClient().get(
        "/schema/",
        HTTP_ACCEPT="application/json",
    )

    assert response.status_code == 200
    schema = response.json()

    collection_operations = schema["paths"]["/api/v1/categories/"]
    assert collection_operations["post"]["tags"] == ["Categories"]
    assert "201" in collection_operations["post"]["responses"]

    detail_operations = schema["paths"]["/api/v1/categories/{id}/"]
    assert set(detail_operations) == {"put", "patch", "delete"}
    assert all(
        operation["tags"] == ["Categories"]
        for operation in detail_operations.values()
    )


@pytest.mark.django_db
def test_openapi_schema_documents_department_write_operations():
    response = APIClient().get(
        "/schema/",
        HTTP_ACCEPT="application/json",
    )

    assert response.status_code == 200
    paths = response.json()["paths"]

    department_collection = paths["/api/v1/departments/"]
    assert department_collection["post"]["tags"] == ["Departments"]
    assert "201" in department_collection["post"]["responses"]

    department_detail = paths["/api/v1/departments/{id}/"]
    assert {"get", "put", "patch", "delete"} == set(department_detail)
    assert all(
        operation["tags"] == ["Departments"]
        for operation in department_detail.values()
    )


@pytest.mark.django_db
def test_openapi_schema_documents_popular_department_post():
    response = APIClient().get(
        "/schema/",
        HTTP_ACCEPT="application/json",
    )

    assert response.status_code == 200
    popular_department_operations = response.json()["paths"][
        "/api/v1/departments/popular/"
    ]
    assert popular_department_operations["post"]["tags"] == ["Departments"]
    assert "requestBody" in popular_department_operations["post"]
    assert "201" in popular_department_operations["post"]["responses"]


@pytest.mark.django_db
def test_openapi_schema_documents_incident_and_service_subcategory_writes():
    response = APIClient().get(
        "/schema/",
        HTTP_ACCEPT="application/json",
    )

    assert response.status_code == 200
    paths = response.json()["paths"]

    incident_subcategories = paths[
        "/api/v1/categories/{category_id}/subcategories/"
    ]
    assert incident_subcategories["post"]["tags"] == [
        "Incident Subcategories"
    ]

    incident_subcategory_detail = paths["/api/v1/subcategories/{id}/"]
    assert set(incident_subcategory_detail) == {"put", "patch", "delete"}
    assert all(
        operation["tags"] == ["Incident Subcategories"]
        for operation in incident_subcategory_detail.values()
    )

    service_categories = paths["/api/v1/service-categories/"]
    assert service_categories["post"]["tags"] == [
        "Services"
    ]
    assert service_categories["post"].get("security", []) == []

    service_category_detail = paths["/api/v1/service-categories/{id}/"]
    assert set(service_category_detail) == {"put", "patch", "delete"}
    assert all(
        operation["tags"] == ["Services"]
        for operation in service_category_detail.values()
    )
    assert {"basicAuth": []} in service_category_detail["put"]["security"]

    service_subcategories = paths[
        "/api/v1/categories/{category_id}/service-subcategories/"
    ]
    assert service_subcategories["get"]["tags"] == [
        "Service Subcategories"
    ]
    assert service_subcategories["post"]["tags"] == [
        "Service Subcategories"
    ]
    request_schema = service_subcategories["post"]["requestBody"][
        "content"
    ]["application/json"]["schema"]
    assert request_schema["$ref"] == (
        "#/components/schemas/ServiceSubcategory"
    )
    service_subcategory_schema = response.json()["components"]["schemas"][
        "ServiceSubcategory"
    ]
    assert {
        "name",
        "priority",
        "sla",
        "description",
        "category",
    }.issubset(service_subcategory_schema["properties"])
    assert {"name", "priority", "sla"} <= set(
        service_subcategory_schema["required"]
    )

    service_subcategory_detail = paths[
        "/api/v1/service-subcategories/{id}/"
    ]
    assert set(service_subcategory_detail) == {"put", "patch", "delete"}
    assert all(
        operation["tags"] == ["Service Subcategories"]
        for operation in service_subcategory_detail.values()
    )


@pytest.mark.django_db
def test_openapi_schema_documents_subcategory_response():

    client = APIClient()

    response = client.get(
        "/schema/",
        HTTP_ACCEPT="application/json",
    )

    assert response.status_code == 200

    schema = response.json()

    subcategory_endpoint = schema["paths"][
        "/api/v1/categories/{category_id}/subcategories/"
    ]["get"]

    assert "200" in subcategory_endpoint["responses"]

    response_schema = subcategory_endpoint["responses"]["200"]["content"][
        "application/json"
    ]["schema"]

    assert "$ref" in response_schema["items"]

    assert response_schema["items"]["$ref"] == (
        "#/components/schemas/Subcategory"
    )


@pytest.mark.django_db
def test_openapi_schema_documents_service_request():

    client = APIClient()

    response = client.get(
        "/schema/",
        HTTP_ACCEPT="application/json",
    )

    assert response.status_code == 200

    schema = response.json()

    assert "/api/v1/services/" in schema["paths"]

    service_endpoint = schema["paths"]["/api/v1/services/"]["post"]

    assert "requestBody" in service_endpoint

    request_schema = service_endpoint["requestBody"]["content"][
        "application/json"
    ]["schema"]

    assert request_schema["$ref"] == "#/components/schemas/Ticket"

    assert "201" in service_endpoint["responses"]

    response_schema = service_endpoint["responses"]["201"]["content"][
        "application/json"
    ]["schema"]

    assert response_schema["$ref"] == "#/components/schemas/Ticket"

# Edge case tests for incident history endpoint in OpenAPI schema.
@pytest.mark.django_db
def test_openapi_schema_documents_incident_history_endpoint():
    client = APIClient()

    response = client.get(
        "/schema/",
        HTTP_ACCEPT="application/json",
    )

    assert response.status_code == 200

    schema = response.json()

    history_path = "/api/v1/incidents/history/"

    assert history_path in schema["paths"]

    history_endpoint = schema["paths"][history_path]

    assert "get" in history_endpoint
    assert "200" in history_endpoint["get"]["responses"]
