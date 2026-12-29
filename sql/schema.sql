DROP SCHEMA IF EXISTS workload CASCADE;
CREATE SCHEMA workload;
SET search_path=workload;
CREATE TABLE customer(
 id bigint PRIMARY KEY, tenant int NOT NULL, name text, email text UNIQUE, document text UNIQUE,
 phone text, city text, state char(2), postcode text, street text, house_no int, country char(2),
 birth date, registered date, status text, segment text, consent boolean, currency char(3),
 credit_cents bigint, balance bigint NOT NULL CHECK(balance>=0), risk int, rating numeric(6,2),
 branch int, account text, plan text, manager int, employees int, revenue bigint,
 metadata jsonb, note text, revision int, active boolean
);
CREATE INDEX portfolio ON customer(tenant,id);
CREATE TABLE invoice(
 id bigint PRIMARY KEY, customer_id bigint REFERENCES customer, due date, cents bigint CHECK(cents>0), paid boolean DEFAULT false
);
CREATE INDEX outstanding ON invoice(customer_id,due) WHERE NOT paid;
CREATE TABLE receipt(invoice_id bigint PRIMARY KEY REFERENCES invoice, cents bigint);
CREATE TABLE ledger(
 tx bigint, customer_id bigint REFERENCES customer, delta bigint NOT NULL, PRIMARY KEY(tx,customer_id)
);
CREATE INDEX history ON ledger(customer_id,tx);
