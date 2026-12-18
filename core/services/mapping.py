from typing import Optional, Any

from django.contrib.contenttypes.models import ContentType
from ..models import ExternalMapping, Team, League, Country


def create_mapping(
    external_name: str,
    model_class,
    object_id: Optional[int] = None,
    country_id: Optional[int] = None,
    provider: Optional[str] = "api-sports"
    ):
    """
    Creates a mapping for any model class (Team, League, Country).
    Existing mappings are preserved.
    """

    content_type = ContentType.objects.get_for_model(model_class)

    mapping, created = ExternalMapping.objects.get_or_create(
        provider=provider,
        external_name=external_name,
        content_type=content_type,
        country_id=country_id,
        defaults={
            'object_id': object_id
        }
    )

    return mapping



def get_internal_object(
        api_name: str,
        model_class: type,
        country: Optional[Any] = None
    ):
    """
    Retrieves the mapped internal object (League, Team, Country) for a given external API name.
    'country' can be a Country model instance, a country_id integer, or None.
    """
    try:
        model_type = ContentType.objects.get_for_model(model_class)

        # Extract country ID if a model instance was passed
        country_id = country.id if hasattr(country, 'id') else country

        mapping = ExternalMapping.objects.select_related('content_type').get(
            external_name=api_name,
            content_type=model_type,
            country_id=country_id
        )
        return mapping.internal_object

    except (ExternalMapping.DoesNotExist, ExternalMapping.MultipleObjectsReturned):
        return None
