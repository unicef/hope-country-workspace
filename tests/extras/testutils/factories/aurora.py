import factory
import factory.fuzzy

from country_workspace.contrib.aurora.models import Project, Registration

from .base import AutoRegisterModelFactory
from .program import ProgramFactory

# Above the ids tests hard-code: `reference_pk` is not unique in the DB, so a clash makes the Aurora sync fail.
FIRST_REFERENCE_PK = 1000


class ProjectFactory(AutoRegisterModelFactory):
    name = factory.Sequence(lambda n: f"Project {n}")
    reference_pk = factory.Sequence(lambda n: FIRST_REFERENCE_PK + n)
    program = factory.SubFactory(ProgramFactory)

    class Meta:
        model = Project
        django_get_or_create = ("name",)


class RegistrationFactory(AutoRegisterModelFactory):
    name = factory.Sequence(lambda n: f"Registration {n}")
    active = factory.fuzzy.FuzzyChoice([True, False])
    reference_pk = factory.Sequence(lambda n: FIRST_REFERENCE_PK + n)
    project = factory.SubFactory(ProjectFactory)

    class Meta:
        model = Registration
        django_get_or_create = ("name",)
