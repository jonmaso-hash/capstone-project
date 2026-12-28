from django.urls import path
from . import views

app_name = 'pages'

urlpatterns = [
    path('', views.home_view, name='root'),
    path('home/', views.home_view, name='home'),
    path('contact/', views.contact_view, name='contact'),
    path('bulletin_board/', views.bulletin_board, name='bulletin_board'),
    path('thank-you/', views.thank_you_view, name='thank_you'),
    path('waitlist/', views.waitlist_join, name='waitlist'),
    path('privacy/', views.privacy, name='privacy'),
    path('privacy/analytics/', views.analytics_consent, name='analytics_consent'),
    path('terms/', views.terms, name='terms'),
    path('regulatory-positioning/', views.regulatory_positioning, name='regulatory_positioning'),

]