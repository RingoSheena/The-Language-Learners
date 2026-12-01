-- AlterTable
ALTER TABLE "User" ADD COLUMN "personalSchedule" BOOLEAN NOT NULL DEFAULT true;
ALTER TABLE "User" ADD COLUMN "memory" JSONB;
