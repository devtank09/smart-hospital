-- One database per service (ADR-006). Local only; Azure uses Bicep (modules/postgres.bicep).
CREATE DATABASE identity;
CREATE DATABASE patient;
CREATE DATABASE doctor_staff;
CREATE DATABASE appointment;
CREATE DATABASE emr;
CREATE DATABASE lab;
CREATE DATABASE pharmacy;
CREATE DATABASE billing;
CREATE DATABASE bed_ward;
CREATE DATABASE notification;
CREATE DATABASE orchestrator;
