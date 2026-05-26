from django.urls import path, include
from rest_framework.routers import DefaultRouter
from .views import ExamViewSet, ExamEnrollmentViewSet, CourseViewSet
from .analytics_views import FacultyAnalyticsView

router = DefaultRouter()
router.register(r'exams', ExamViewSet, basename='exam')
router.register(r'enrollments', ExamEnrollmentViewSet, basename='enrollment')
router.register(r'courses', CourseViewSet, basename='course')

urlpatterns = [
    path('courses/verify/<int:pk>', CourseViewSet.as_view({'get': 'verify_course'}), name='course-verify-legacy'),
    path('', include(router.urls)),
    path('analytics/faculty/', FacultyAnalyticsView.as_view(), name='faculty-analytics'),
]
